"""Time-safe triple-barrier labels and experience-card selection.

This module is a public, hardened contract distilled from an in-development
production prototype. It never fetches market data or calls a model.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib


@dataclass(frozen=True)
class Bar:
    open_ms: int
    close_ms: int
    high: float
    low: float
    close: float

    def __post_init__(self) -> None:
        if self.close_ms <= self.open_ms or self.high < self.low:
            raise ValueError("invalid bar bounds")


@dataclass(frozen=True)
class TripleBarrierLabel:
    tb_label: str
    tb_bar: int
    mfe_R: float
    mae_R: float
    hold_to_time_R: float


def triple_barrier_label(
    entry: float,
    stop: float,
    target: float,
    position_side: str,
    bars: list[Bar],
    *,
    start_ms: int,
    as_of_ms: int,
    max_bars: int = 96,
) -> TripleBarrierLabel:
    """Label an episode using only closed bars visible at ``as_of_ms``.

    When target and stop are touched in the same bar, stop wins conservatively.
    ``mae_R`` is negative (or zero), while ``mfe_R`` is positive (or zero).
    """
    side = position_side.upper()
    risk = abs(float(entry) - float(stop))
    if side not in {"LONG", "SHORT"} or risk <= 0 or max_bars <= 0:
        raise ValueError("invalid side, stop distance or horizon")
    if as_of_ms <= start_ms:
        raise ValueError("as_of_ms must be later than start_ms")
    if (side == "LONG" and not (stop < entry < target)) or (
        side == "SHORT" and not (target < entry < stop)
    ):
        raise ValueError("target and stop must surround entry for the direction")

    horizon = [b for b in bars if start_ms < b.close_ms <= as_of_ms]
    horizon.sort(key=lambda b: b.close_ms)
    if not horizon:
        raise ValueError("no completed bars available for labeling")
    selected = horizon[:max_bars]
    is_long = side == "LONG"
    mfe = mae = 0.0
    label = "time"
    hit_bar = len(selected)

    for index, bar in enumerate(selected, 1):
        favorable = (bar.high - entry) / risk if is_long else (entry - bar.low) / risk
        adverse = (bar.low - entry) / risk if is_long else (entry - bar.high) / risk
        mfe = max(mfe, favorable)
        mae = min(mae, adverse)
        hit_target = bar.high >= target if is_long else bar.low <= target
        hit_stop = bar.low <= stop if is_long else bar.high >= stop
        if hit_stop or hit_target:
            label = "sl" if hit_stop else "tp"
            hit_bar = index
            break

    last = selected[hit_bar - 1].close if label != "time" else selected[-1].close
    hold_r = (last - entry) / risk if is_long else (entry - last) / risk
    return TripleBarrierLabel(
        tb_label=label,
        tb_bar=hit_bar,
        mfe_R=round(mfe, 6),
        mae_R=round(mae, 6),
        hold_to_time_R=round(hold_r, 6),
    )


@dataclass(frozen=True)
class ExperienceCard:
    card_id: str
    episode_id: str
    symbol: str
    position_side: str
    side: str
    regime: str
    start_ms: int
    end_ms: int
    created_ms: int
    labels: TripleBarrierLabel

    def __post_init__(self) -> None:
        expected_side = {"tp": "win", "sl": "loss"}.get(self.labels.tb_label, "unresolved")
        if self.side != expected_side:
            raise ValueError("card side must match triple-barrier label")
        if self.end_ms < self.start_ms or self.created_ms < self.end_ms:
            raise ValueError("card timestamps are inconsistent")


def make_card(
    episode_id: str,
    symbol: str,
    position_side: str,
    regime: str,
    start_ms: int,
    end_ms: int,
    created_ms: int,
    labels: TripleBarrierLabel,
) -> ExperienceCard:
    side = {"tp": "win", "sl": "loss"}.get(labels.tb_label, "unresolved")
    identity = f"{episode_id}|{symbol}|{position_side}|{end_ms}|{labels.tb_label}"
    return ExperienceCard(
        card_id=hashlib.sha256(identity.encode()).hexdigest()[:16],
        episode_id=episode_id,
        symbol=symbol,
        position_side=position_side,
        side=side,
        regime=regime,
        start_ms=start_ms,
        end_ms=end_ms,
        created_ms=created_ms,
        labels=labels,
    )


def select_cards(
    cards: list[ExperienceCard],
    side: str,
    limit: int,
    *,
    as_of_ms: int,
    regime: str | None = None,
    query_interval_ms: tuple[int, int] | None = None,
    overlap_padding_ms: int = 0,
    exclude_episode_ids: frozenset[str] = frozenset(),
) -> list[ExperienceCard]:
    """Select non-overlapping historical cards that were already available.

    Same-regime cards rank before other regimes; ties use newest completed
    episode and then a stable card id. Unresolved timeout labels are never used.
    """
    if side not in {"win", "loss"} or limit < 0 or overlap_padding_ms < 0:
        raise ValueError("invalid selection parameters")
    eligible = []
    for card in cards:
        if card.side != side or card.created_ms > as_of_ms or card.episode_id in exclude_episode_ids:
            continue
        if query_interval_ms is not None:
            q_start, q_end = query_interval_ms
            if q_end < q_start:
                raise ValueError("invalid query interval")
            before_query = card.end_ms + overlap_padding_ms < q_start
            after_query = card.start_ms - overlap_padding_ms > q_end
            if not (before_query or after_query):
                continue
        eligible.append(card)

    eligible.sort(key=lambda c: (
        regime is not None and c.regime != regime,
        -c.end_ms,
        c.card_id,
    ))
    return eligible[:limit]


def build_context(
    cards: list[ExperienceCard],
    *,
    as_of_ms: int,
    regime: str | None = None,
    query_interval_ms: tuple[int, int] | None = None,
    win_limit: int = 30,
    loss_limit: int = 30,
    overlap_padding_ms: int = 0,
) -> dict[str, list[ExperienceCard]]:
    common = dict(
        as_of_ms=as_of_ms,
        regime=regime,
        query_interval_ms=query_interval_ms,
        overlap_padding_ms=overlap_padding_ms,
    )
    return {
        "winning_cards": select_cards(cards, "win", win_limit, **common),
        "losing_cards": select_cards(cards, "loss", loss_limit, **common),
    }
