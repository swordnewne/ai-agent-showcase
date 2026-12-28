"""Three-way snapshot comparison by stable identity, never by display index."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RowState:
    stable_id: str
    origin_keys: tuple[str, ...]
    start_ms: int
    end_ms: int
    text: str
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.stable_id or not self.origin_keys or self.end_ms <= self.start_ms:
            raise ValueError("row identity and bounds are required")

    def value(self) -> tuple:
        return self.origin_keys, self.start_ms, self.end_ms, self.text, self.tags


@dataclass(frozen=True)
class Snapshot:
    package_id: str
    task_id: str
    audio_sha256: str
    rows: tuple[RowState, ...]

    def __post_init__(self) -> None:
        ids = [r.stable_id for r in self.rows]
        if len(ids) != len(set(ids)):
            raise ValueError("stable_id must be unique")

    def mapping(self) -> dict[str, RowState]:
        return {r.stable_id: r for r in self.rows}


@dataclass(frozen=True)
class Reconciliation:
    classifications: dict[str, str]
    blockers: tuple[str, ...]

    @property
    def local_only_ids(self) -> tuple[str, ...]:
        if self.blockers:
            return ()
        return tuple(k for k, v in sorted(self.classifications.items()) if v == "LOCAL_ONLY")


def compare_snapshots(
    last_saved: Snapshot,
    current_live: Snapshot,
    local_target: Snapshot,
    scope_ids: tuple[str, ...],
) -> Reconciliation:
    """Classify differences; never emit write instructions.

    ALREADY_APPLIED : live already equals the local target.
    LOCAL_ONLY      : live still equals last_saved and only local changed.
    REMOTE_ONLY     : live changed elsewhere while local stayed at last_saved.
    CONFLICT        : live and local diverge from different bases.
    """
    identities = [(s.package_id, s.task_id, s.audio_sha256) for s in (last_saved, current_live, local_target)]
    if len(set(identities)) != 1:
        raise ValueError("snapshots belong to different tasks or audio")
    maps = [s.mapping() for s in (last_saved, current_live, local_target)]
    blockers = []
    for region_id in scope_ids:
        if any(region_id not in m for m in maps):
            blockers.append(f"scope_region_missing:{region_id}")
    for region_id in set(maps[0]) | set(maps[1]):
        if region_id in scope_ids:
            continue
        old = maps[0].get(region_id)
        live = maps[1].get(region_id)
        if old is None or live is None or old.value() != live.value():
            blockers.append(f"protected_region_changed:{region_id}")

    result = {}
    for region_id in sorted(set(scope_ids)):
        if any(region_id not in m for m in maps):
            result[region_id] = "UNVERIFIED"
            continue
        saved, live, local = (m[region_id].value() for m in maps)
        if live == local:
            result[region_id] = "ALREADY_APPLIED"
        elif saved == live:
            result[region_id] = "LOCAL_ONLY"
        elif saved == local:
            result[region_id] = "REMOTE_ONLY"
        else:
            result[region_id] = "CONFLICT"
    return Reconciliation(result, tuple(sorted(set(blockers))))
