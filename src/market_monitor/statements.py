"""Provenance and freshness gate for public trader position statements.

Monitoring platforms expose order events for every user, while direct position snapshots
depend on the trader's positionShow switch. This module prevents order-flow inference from
being reported as a confirmed platform position, and prevents stale snapshots from being
presented as current holdings.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


VALID_SOURCES = {"platform_snapshot", "operation_stream"}


@dataclass(frozen=True)
class PositionObservation:
    symbol: str
    side: str
    notional: Decimal
    source: str
    as_of: datetime
    position_visible: bool

    def __post_init__(self) -> None:
        if not self.symbol or not isinstance(self.symbol, str):
            raise ValueError("交易标的不能为空")
        if self.side not in {"LONG", "SHORT", "FLAT"}:
            raise ValueError("仓位方向必须为 LONG/SHORT/FLAT")
        if not isinstance(self.notional, Decimal) or self.notional < 0:
            raise ValueError("名义价值必须为非负 Decimal")
        if self.source not in VALID_SOURCES:
            raise ValueError("未知持仓陈述来源")
        if self.as_of.tzinfo is None or self.as_of.utcoffset() is None:
            raise ValueError("时间戳必须带时区")
        if not isinstance(self.position_visible, bool):
            raise ValueError("position_visible 必须为布尔值")

    @property
    def basis(self) -> str:
        if self.source == "platform_snapshot" and self.position_visible:
            return "reported"
        return "inferred_only"


def classify_position(
    symbol: str,
    observation: PositionObservation | None,
    now: datetime,
    *,
    max_age_seconds: int = 900,
) -> dict:
    """Classify whether a position claim is directly reported, inferred, stale or absent."""
    if max_age_seconds <= 0:
        raise ValueError("max_age_seconds 必须为正整数")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("当前时间必须带时区")
    if observation is None:
        return {
            "symbol": symbol, "basis": "unavailable", "freshness": "none",
            "can_claim_current_position": False, "side": None, "notional": None,
            "age_seconds": None, "as_of": None,
            "label": "当前无可用持仓证据",
        }
    if observation.symbol != symbol:
        raise ValueError("观测标的与查询标的不一致")
    age = (now - observation.as_of).total_seconds()
    fresh = 0 <= age <= max_age_seconds
    basis = observation.basis
    can_claim = basis == "reported" and fresh
    if not fresh:
        label = f"仓位快照已过期（距今 {int(age)} 秒），不作为当前持仓陈述"
    elif basis == "reported":
        label = f"平台公开持仓快照：{observation.side}，名义价值 {observation.notional:.2f}"
    else:
        label = f"订单流反推（非平台直接持仓）：{observation.side}，名义价值 {observation.notional:.2f}"
    return {
        "symbol": symbol, "basis": basis,
        "freshness": "fresh" if fresh else "stale",
        "can_claim_current_position": can_claim,
        "side": observation.side, "notional": observation.notional,
        "age_seconds": age, "as_of": observation.as_of.isoformat(),
        "label": label,
    }
