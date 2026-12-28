"""Deterministic, zero-network planning and hard budget contracts for transcript review.

Distilled from the production multimodal review planner. Inputs are already verified
in-memory records (ASR segments and derived JPEG metadata), so this module never opens
image files, creates directories, or builds HTTP clients.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import math
import re
from typing import Any, Sequence


RISK_PATTERNS = {
    "number": re.compile(r"\d|[零一二三四五六七八九十百千万亿两]+"),
    "unit": re.compile(r"(?:%|％|元|块|万|亿|千|百|秒|分钟|小时|天|年|倍|美元|人民币|USDT?)"),
    "negation": re.compile(r"不是|没有|没|不|无|未|别|勿|难以|并非"),
    "qualifier": re.compile(r"只有|除非|通常|可能|大概|一般|至少|至多|仅|几乎|未必"),
    "english": re.compile(r"[A-Za-z]"),
}
HIGH_RISK_TAGS = frozenset({"asr_review", "number", "unit", "negation", "qualifier", "entity"})


class BudgetExhausted(RuntimeError):
    """Raised before a new request when a persisted hard budget is exhausted."""


def canonical_hash(payload: Any) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def content_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def risk_tags(text: str, asr_review: bool = False, entity_terms: Sequence[str] = ()) -> tuple[str, ...]:
    tags = ["asr_review"] if asr_review else []
    for name, pattern in RISK_PATTERNS.items():
        if pattern.search(text):
            tags.append(name)
    if any(term and term in text for term in entity_terms):
        tags.append("entity")
    return tuple(tags)


@dataclass(frozen=True)
class ReviewConfig:
    window_seconds: float = 45.0
    max_lines_per_batch: int = 30
    context_lines: int = 1
    frame_tolerance_seconds: float = 3.0
    max_frames_per_segment: int = 2
    max_batch_image_bytes: int = 2_000_000
    max_attempts: int = 100
    max_retries_per_batch: int = 2
    max_total_image_bytes: int = 50_000_000
    prompt_version: str = "review-prompt-v2"
    schema_version: str = "review-schema-v1"
    text_only: bool = False

    def __post_init__(self) -> None:
        for name in (
            "max_lines_per_batch", "max_frames_per_segment", "max_batch_image_bytes",
            "max_attempts", "max_total_image_bytes",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} 必须为正整数")
        for name in ("context_lines", "max_retries_per_batch"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} 必须为非负整数")
        for name in ("window_seconds", "frame_tolerance_seconds"):
            value = getattr(self, name)
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value < 0):
                raise ValueError(f"{name} 必须为有限非负数")
        if not self.prompt_version.strip() or not self.schema_version.strip():
            raise ValueError("提示词与 Schema 版本不能为空")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def fingerprint(self) -> str:
        return canonical_hash(self.to_dict())


@dataclass(frozen=True)
class Segment:
    cid: str
    segment_id: int
    start: float
    end: float
    text: str
    risk_tags: tuple[str, ...] = field(default_factory=tuple)

    @property
    def key(self) -> str:
        return f"{self.cid}:{self.segment_id}"

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["risk_tags"] = list(self.risk_tags)
        return payload


@dataclass(frozen=True)
class FrameEvidence:
    cid: str
    frame_id: str
    time: float
    ocr: str
    sha256: str
    byte_size: int

    def __post_init__(self) -> None:
        if (isinstance(self.byte_size, bool) or not isinstance(self.byte_size, int)
                or self.byte_size <= 0):
            raise ValueError("派生图片字节数必须为正整数")
        if not math.isfinite(self.time) or self.time < 0:
            raise ValueError("画面时间必须为有限非负数")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ReviewBatch:
    batch_id: str
    cid: str
    target_segments: tuple[Segment, ...]
    context_segments: tuple[Segment, ...]
    matched_frames: tuple[FrameEvidence, ...]
    segment_frames: dict[str, tuple[str, ...]]
    evidence_status: dict[str, str]

    @property
    def image_bytes(self) -> int:
        return sum(frame.byte_size for frame in self.matched_frames)

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "cid": self.cid,
            "target_segment_ids": [s.segment_id for s in self.target_segments],
            "context_segment_ids": [s.segment_id for s in self.context_segments],
            "matched_frames": [f.frame_id for f in self.matched_frames],
            "segment_frames": {k: list(v) for k, v in self.segment_frames.items()},
            "evidence_status": dict(self.evidence_status),
            "image_bytes": self.image_bytes,
        }


@dataclass(frozen=True)
class ReviewPlan:
    plan_id: str
    cid: str
    source_fingerprint: str
    config_fingerprint: str
    review_mode: str
    prompt_version: str
    schema_version: str
    config: ReviewConfig
    batches: tuple[ReviewBatch, ...]
    budget_estimate: dict[str, Any]

    def public_summary(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "cid": self.cid,
            "source_fingerprint": self.source_fingerprint,
            "config_fingerprint": self.config_fingerprint,
            "review_mode": self.review_mode,
            "batches": [batch.to_dict() for batch in self.batches],
            "budget_estimate": dict(self.budget_estimate),
        }


class ReviewPlanner:
    """Build immutable review batches from memory; never touches network or disk."""

    def build(
        self,
        cid: str,
        segments: Sequence[Segment],
        frames: Sequence[FrameEvidence] = (),
        config: ReviewConfig | None = None,
        *,
        source_label: str = "local-faster-whisper",
        max_segments: int | None = None,
    ) -> ReviewPlan:
        config = config or ReviewConfig()
        if not isinstance(cid, str) or not cid.strip():
            raise ValueError("cid 必须为非空字符串")
        if not segments:
            raise ValueError("转写片段不能为空")
        for segment in segments:
            if segment.cid != cid:
                raise ValueError("片段 CID 与计划 CID 不一致")
            if segment.end <= segment.start:
                raise ValueError("片段结束时间必须大于开始时间")
        if (max_segments is not None and
                (isinstance(max_segments, bool) or not isinstance(max_segments, int) or max_segments <= 0)):
            raise ValueError("max_segments 必须为正整数或 None")

        all_rows = sorted(segments, key=lambda s: (s.start, s.segment_id))
        rows = list(all_rows[:max_segments] if max_segments is not None else all_rows)
        active_frames = () if config.text_only else tuple(sorted(frames, key=lambda f: (f.time, f.frame_id)))
        for frame in active_frames:
            if frame.cid != cid:
                raise ValueError("画面 CID 与计划 CID 不一致")

        groups = self._groups(rows, config)
        batches = tuple(self._batches(groups, all_rows, active_frames, config))
        transcript_fingerprint = canonical_hash([s.to_dict() for s in rows])
        frame_set_fingerprint = canonical_hash([f.to_dict() for f in active_frames])
        review_mode = "text_only" if config.text_only else "multimodal"
        source_fingerprint = canonical_hash({
            "source_label": source_label,
            "transcript_sha256": transcript_fingerprint,
            "frame_set_sha256": frame_set_fingerprint,
            "review_mode": review_mode,
        })
        plan_id = "rp-" + canonical_hash({
            "source": source_fingerprint,
            "config": config.fingerprint,
            "batches": [batch.batch_id for batch in batches],
            "prompt": config.prompt_version,
            "schema": config.schema_version,
        })[:24]
        per_pass_image_bytes = sum(batch.image_bytes for batch in batches)
        max_attempts = min(config.max_attempts, len(batches) * (config.max_retries_per_batch + 1))
        upper_bound_bytes = per_pass_image_bytes * max_attempts
        estimate = {
            "batch_count": len(batches),
            "source_segment_count": len(all_rows),
            "target_segment_count": len(rows),
            "unselected_segment_count": len(all_rows) - len(rows),
            "selection": "partial" if len(rows) < len(all_rows) else "full",
            "review_mode": review_mode,
            "request_attempts_upper_bound": max_attempts,
            "image_bytes_per_pass": per_pass_image_bytes,
            "image_bytes_upper_bound": upper_bound_bytes,
            "max_total_image_bytes": config.max_total_image_bytes,
            "effective_image_budget_bytes": min(upper_bound_bytes, config.max_total_image_bytes),
            "input_characters_per_pass": sum(len(segment.text) for segment in rows),
            "cost_status": "unknown_until_provider_usage",
        }
        return ReviewPlan(
            plan_id=plan_id, cid=cid, source_fingerprint=source_fingerprint,
            config_fingerprint=config.fingerprint, review_mode=review_mode,
            prompt_version=config.prompt_version, schema_version=config.schema_version,
            config=config, batches=batches, budget_estimate=estimate,
        )

    @staticmethod
    def _groups(rows: list[Segment], config: ReviewConfig) -> list[list[Segment]]:
        groups: list[list[Segment]] = []
        current: list[Segment] = []
        window_start = 0.0
        for row in rows:
            if current and (len(current) >= config.max_lines_per_batch
                            or row.end - window_start > config.window_seconds):
                groups.append(current)
                current = []
            if not current:
                window_start = row.start
            current.append(row)
        if current:
            groups.append(current)
        return groups

    @staticmethod
    def _batches(groups, rows, frames, config) -> list[ReviewBatch]:
        index = {segment.key: position for position, segment in enumerate(rows)}
        batches = []
        for group in groups:
            first = index[group[0].key]
            last = index[group[-1].key]
            target_keys = {segment.key for segment in group}
            context = list(rows[max(0, first - config.context_lines):first])
            context += list(rows[last + 1:last + 1 + config.context_lines])
            context = [segment for segment in context if segment.key not in target_keys]
            segment_frames: dict[str, tuple[str, ...]] = {}
            statuses: dict[str, str] = {}
            used_frames: dict[str, FrameEvidence] = {}
            for segment in group:
                inside = []
                nearby = []
                for frame in frames:
                    if segment.start <= frame.time <= segment.end:
                        distance = abs(frame.time - (segment.start + segment.end) / 2)
                        inside.append((distance, frame))
                    else:
                        gap = segment.start - frame.time if frame.time < segment.start else frame.time - segment.end
                        if gap <= config.frame_tolerance_seconds:
                            nearby.append((gap, frame))
                selected = [item[1] for item in sorted(inside, key=lambda i: (i[0], i[1].frame_id))]
                selected += [item[1] for item in sorted(nearby, key=lambda i: (i[0], i[1].frame_id))]
                selected = selected[:config.max_frames_per_segment]
                segment_frames[segment.key] = tuple(item.frame_id for item in selected)
                for item in selected:
                    used_frames[item.frame_id] = item
                if config.text_only:
                    statuses[segment.key] = "text_only"
                else:
                    statuses[segment.key] = "matched" if selected else "no_match"
            batch_payload = {
                "targets": [segment.key for segment in group],
                "context": [segment.key for segment in context],
                "frames": segment_frames,
                "config": config.fingerprint,
            }
            batch_id = "rb-" + canonical_hash(batch_payload)[:24]
            image_bytes = sum(frame.byte_size for frame in used_frames.values())
            if image_bytes > config.max_batch_image_bytes:
                raise ValueError(f"批次图片超过字节上限：{batch_id}")
            batches.append(ReviewBatch(
                batch_id=batch_id, cid=group[0].cid, target_segments=tuple(group),
                context_segments=tuple(context), matched_frames=tuple(used_frames.values()),
                segment_frames=segment_frames, evidence_status=statuses,
            ))
        return batches


class BudgetLedger:
    """Reference hard-budget gate mirroring pre-request persistence checks."""

    def __init__(self, plan: ReviewPlan):
        self.plan = plan
        self.attempts = 0
        self.image_bytes = 0
        self._succeeded: set[str] = set()

    def begin_attempt(self, batch_id: str, image_bytes: int) -> int:
        known = {batch.batch_id: batch for batch in self.plan.batches}
        if batch_id not in known:
            raise ValueError("未知批次，拒绝发起请求")
        if batch_id in self._succeeded:
            raise ValueError("成功批次不能重复发起请求")
        expected_bytes = known[batch_id].image_bytes
        if image_bytes != expected_bytes:
            raise ValueError("请求图片字节数与该批次计划不符")
        limit_attempts = self.plan.budget_estimate["request_attempts_upper_bound"]
        if self.attempts >= limit_attempts:
            raise BudgetExhausted("请求尝试预算已耗尽")
        if self.image_bytes + image_bytes > self.plan.config.max_total_image_bytes:
            raise BudgetExhausted("图片传输字节预算已耗尽")
        self.attempts += 1
        self.image_bytes += image_bytes
        return self.attempts

    def complete_batch(self, batch_id: str) -> None:
        self._succeeded.add(batch_id)

    def is_complete(self, batch_id: str) -> bool:
        return batch_id in self._succeeded
