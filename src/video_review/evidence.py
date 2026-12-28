"""Strict candidate validation and human-in-the-loop evidence lifecycle.

Mirrors the production rules:
- candidates cover every target segment exactly once and never context segments;
- evidence references are whitelisted per segment; `none` stands alone without an id;
- stale marking is isolated by review_mode and never deletes history;
- only the latest human accepted/edited decision on a non-stale corrected candidate
  may produce a correction, and application never mutates original transcripts.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Sequence

from .planning import HIGH_RISK_TAGS, ReviewBatch, Segment, canonical_hash, content_sha256


class ResponseValidationError(ValueError):
    """Raised when a model payload violates schema or evidence binding."""


@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    cid: str
    segment_id: int
    original_text_sha256: str
    candidate_text: str
    status: str
    reason: str
    evidence_refs: tuple[dict[str, Any], ...]
    local_risk_tags: tuple[str, ...]
    model_risk_tags: tuple[str, ...]
    review_required: bool
    batch_id: str
    review_mode: str
    source_fingerprint: str

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["evidence_refs"] = [dict(ref) for ref in self.evidence_refs]
        payload["local_risk_tags"] = list(self.local_risk_tags)
        payload["model_risk_tags"] = list(self.model_risk_tags)
        return payload


def validate_response(
    batch: ReviewBatch,
    payload: dict[str, Any],
    *,
    review_mode: str,
    source_fingerprint: str,
) -> tuple[Candidate, ...]:
    if not isinstance(payload, dict) or set(payload) != {"candidates"} or not isinstance(payload["candidates"], list):
        raise ResponseValidationError("响应必须且只能包含 candidates 数组")
    targets = {segment.segment_id: segment for segment in batch.target_segments}
    contexts = {segment.segment_id for segment in batch.context_segments}
    allowed_ids = set(targets) | contexts
    seen: set[int] = set()
    results: list[Candidate] = []
    required = {
        "cid", "segment_id", "candidate_text", "status", "reason", "evidence",
        "risk_tags", "review_required",
    }
    for item in payload["candidates"]:
        if not isinstance(item, dict) or set(item) != required:
            raise ResponseValidationError("候选字段缺失或包含额外字段")
        segment_id = item["segment_id"]
        if isinstance(segment_id, bool) or not isinstance(segment_id, int):
            raise ResponseValidationError("segment_id 必须为整数")
        if segment_id not in allowed_ids or segment_id in contexts:
            raise ResponseValidationError("候选引用了非目标或上下文片段")
        if segment_id in seen:
            raise ResponseValidationError("候选片段重复")
        seen.add(segment_id)
        segment = targets[segment_id]
        if item["cid"] != segment.cid:
            raise ResponseValidationError("候选 CID 不匹配")
        text = item["candidate_text"]
        status = item["status"]
        reason = item["reason"]
        if not isinstance(text, str) or status not in {"unchanged", "corrected", "uncertain"}:
            raise ResponseValidationError("候选文本或状态无效")
        if not isinstance(reason, str) or not isinstance(item["review_required"], bool):
            raise ResponseValidationError("候选理由或 review_required 无效")
        if not isinstance(item["risk_tags"], list) or any(not isinstance(tag, str) for tag in item["risk_tags"]):
            raise ResponseValidationError("risk_tags 必须为字符串数组")
        evidence = item["evidence"]
        if not isinstance(evidence, list) or not evidence:
            raise ResponseValidationError("evidence 必须为非空数组")
        clean_evidence = []
        for reference in evidence:
            if not isinstance(reference, dict) or set(reference) - {"type", "id"} or "type" not in reference:
                raise ResponseValidationError("证据引用包含非法字段")
            kind = reference["type"]
            if kind not in {"frame", "OCR", "transcript_context", "none"}:
                raise ResponseValidationError("证据类型无效")
            ref_id = reference.get("id")
            if kind == "none":
                if ref_id is not None or len(evidence) != 1:
                    raise ResponseValidationError("none 证据必须单独出现且无 ID")
            elif kind in {"frame", "OCR"}:
                if ref_id not in batch.segment_frames.get(segment.key, ()):
                    raise ResponseValidationError("画面证据未分配给该片段")
            else:
                if isinstance(ref_id, str) and ":" in ref_id:
                    cid, raw_id = ref_id.rsplit(":", 1)
                    if cid != segment.cid or not raw_id.isdigit():
                        raise ResponseValidationError("转录上下文引用无效")
                    ref_id = int(raw_id)
                if isinstance(ref_id, bool) or not isinstance(ref_id, int) or ref_id not in allowed_ids:
                    raise ResponseValidationError("转录上下文引用超出批次")
            clean_evidence.append({"type": kind, **({"id": ref_id} if ref_id is not None else {})})
        if status == "unchanged" and text != segment.text:
            raise ResponseValidationError("unchanged 候选必须保持原文")
        if status == "corrected":
            if not text.strip() or text == segment.text or not reason.strip():
                raise ResponseValidationError("corrected 必须提供不同文本和非空理由")
            if any(reference["type"] == "none" for reference in clean_evidence):
                raise ResponseValidationError("corrected 必须提供非 none 证据")
        local_high_risk = bool(HIGH_RISK_TAGS.intersection(segment.risk_tags))
        review_required = status != "unchanged" or local_high_risk or item["review_required"]
        identity = {
            "batch_id": batch.batch_id, "cid": segment.cid, "segment_id": segment_id,
            "source_fingerprint": source_fingerprint, "review_mode": review_mode,
            "candidate_text": text, "status": status,
        }
        results.append(Candidate(
            candidate_id="c-" + canonical_hash(identity)[:24],
            cid=segment.cid, segment_id=segment_id,
            original_text_sha256=content_sha256(segment.text), candidate_text=text,
            status=status, reason=reason, evidence_refs=tuple(clean_evidence),
            local_risk_tags=segment.risk_tags, model_risk_tags=tuple(item["risk_tags"]),
            review_required=review_required, batch_id=batch.batch_id,
            review_mode=review_mode, source_fingerprint=source_fingerprint,
        ))
    if seen != set(targets):
        raise ResponseValidationError("响应未完整覆盖每个目标片段")
    return tuple(results)


class ReviewLedger:
    """In-memory reference model of candidate, decision and application state."""

    def __init__(self) -> None:
        self.runs: dict[str, dict[str, Any]] = {}
        self.candidates: dict[str, dict[str, Any]] = {}
        self.decisions: dict[str, dict[str, Any]] = {}
        self._completed_batches: set[tuple[str, str]] = set()
        self._seq = 0

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def start_run(self, run_id: str, source_fingerprint: str, review_mode: str, *, supersede_run_id: str | None = None) -> None:
        if run_id in self.runs:
            raise ValueError("运行 ID 已存在")
        self.runs[run_id] = {
            "run_id": run_id, "source_fingerprint": source_fingerprint,
            "review_mode": review_mode, "stale": False,
        }
        if supersede_run_id is not None:
            if supersede_run_id not in self.runs:
                raise ValueError("被替代的运行不存在")
            for entry in self.candidates.values():
                if entry["run_id"] == supersede_run_id:
                    entry["superseded"] = True

    def complete_batch(self, run_id: str, batch: ReviewBatch, candidates: Sequence[Candidate]) -> None:
        key = (run_id, batch.batch_id)
        if run_id not in self.runs:
            raise ValueError("未知运行")
        if self.runs[run_id]["stale"]:
            raise ValueError("过期运行不能写入新候选")
        if key in self._completed_batches:
            return  # 已完成批次重复回执幂等返回
        for candidate in candidates:
            if candidate.batch_id != batch.batch_id:
                raise ValueError("候选批次与当前批次不一致")
            if candidate.cid not in {s.cid for s in batch.target_segments} or candidate.segment_id not in {s.segment_id for s in batch.target_segments}:
                raise ValueError("候选不属于目标片段")
            self.candidates[candidate.candidate_id] = {
                **candidate.to_dict(), "run_id": run_id, "stale": False,
                "superseded": False, "seq": self._next_seq(),
            }
        self._completed_batches.add(key)

    def record_decision(
        self,
        candidate_id: str,
        decision: str,
        reviewer: str,
        *,
        decision_reason: str = "",
        final_text: str | None = None,
    ) -> str:
        if decision not in {"accepted", "rejected", "edited"}:
            raise ValueError("人工决定必须为 accepted/rejected/edited")
        if not reviewer.strip():
            raise ValueError("人工决定必须记录审核者")
        if decision == "edited" and (not isinstance(final_text, str) or not final_text.strip()):
            raise ValueError("人工改写必须提供 final_text")
        if decision == "edited" and not decision_reason.strip():
            raise ValueError("人工改写必须记录原因")
        entry = self.candidates.get(candidate_id)
        if entry is None:
            raise ValueError("候选不存在")
        if entry["stale"] or entry["superseded"] or self.runs[entry["run_id"]]["stale"]:
            raise ValueError("过期候选不能新增人工决定")
        if decision in {"accepted", "edited"} and entry["status"] != "corrected":
            raise ValueError("只有 corrected 候选可接受或改写")
        decision_id = f"rd-{self._next_seq():06d}"
        self.decisions[decision_id] = {
            "decision_id": decision_id, "candidate_id": candidate_id,
            "decision": decision, "reviewer": reviewer, "decision_reason": decision_reason,
            "final_text": final_text, "seq": self._next_seq(),
        }
        return decision_id

    def mark_stale(self, current_source_fingerprint: str, *, review_mode: str | None = None) -> int:
        marked_runs = set()
        for run_id, run in self.runs.items():
            if review_mode is not None and run["review_mode"] != review_mode:
                continue
            if run["source_fingerprint"] != current_source_fingerprint:
                run["stale"] = True
                marked_runs.add(run_id)
        count = 0
        for entry in self.candidates.values():
            if entry["run_id"] in marked_runs and not entry["stale"]:
                entry["stale"] = True
                count += 1
        return count

    def apply_decisions(
        self,
        decision_ids: Sequence[str],
        segments: Sequence[Segment],
        current_source_fingerprint: str,
        existing_corrections: Sequence[dict[str, Any]] = (),
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        """Return a new correction list without mutating segments or existing_corrections."""
        if not decision_ids:
            raise ValueError("至少指定一个人工决定")
        originals = {segment.segment_id: segment for segment in segments}
        by_id = {item["id"]: dict(item) for item in existing_corrections}
        merged_new: dict[str, Any] = {}
        applied = 0
        skipped = 0
        for decision_id in decision_ids:
            if decision_id not in self.decisions:
                raise ValueError("人工决定不存在")
            decision = self.decisions[decision_id]
            entry = self.candidates[decision["candidate_id"]]
            run = self.runs[entry["run_id"]]
            related = [item for item in self.decisions.values() if item["candidate_id"] == entry["candidate_id"]]
            latest = max(related, key=lambda item: item["seq"])
            if latest["decision_id"] != decision_id:
                raise ValueError("只能应用候选的最新人工决定")
            if decision["decision"] not in {"accepted", "edited"}:
                raise ValueError("rejected 决定不能应用")
            if entry["stale"] or entry["superseded"] or run["stale"]:
                raise ValueError("过期候选不能应用")
            if run["source_fingerprint"] != current_source_fingerprint:
                raise ValueError("当前素材指纹已变化，拒绝应用旧决定")
            segment = originals.get(entry["segment_id"])
            if segment is None or segment.cid != entry["cid"]:
                raise ValueError("人工决定对应片段或 CID 已失效")
            if content_sha256(segment.text) != entry["original_text_sha256"]:
                raise ValueError(f"片段 {entry['segment_id']} 原文已变化，拒绝应用旧决定")
            text = decision["final_text"] if decision["decision"] == "edited" else entry["candidate_text"]
            text = text.strip()
            if not text:
                raise ValueError("正式校订文本不能为空")
            if text == segment.text:
                skipped += 1
                continue
            incoming = {
                "id": segment.segment_id, "cid": segment.cid, "text": text,
                "reason": f"人工 {decision['reviewer']} 复核；候选 {entry['candidate_id']}",
            }
            current = by_id.get(segment.segment_id)
            if current is not None and current["text"] != text:
                raise FileExistsError(f"片段 {segment.segment_id} 已有不同校订，拒绝覆盖人工编辑")
            if current is None and segment.segment_id not in merged_new:
                merged_new[segment.segment_id] = incoming
                applied += 1
        final_map = dict(by_id)
        final_map.update(merged_new)
        ordered = [final_map[key] for key in sorted(final_map)]
        return ordered, {"applied": applied, "skipped": skipped, "corrections_total": len(ordered)}
