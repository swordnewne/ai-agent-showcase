"""开仓规模与余额占比的纯计算；历史缺失时 fail-closed，不伪造轻重标签。

本文件为生产只读监控模块的纯计算原样公开版本，仅依赖标准库 Decimal。
"""
from __future__ import annotations

from decimal import Decimal

OPEN_ACTIONS = {('BUY', 'LONG'), ('SELL', 'SHORT')}


def is_opening(row: dict) -> bool:
    return (row['side'], row['positionSide']) in OPEN_ACTIONS


def percentile(values: list[Decimal], q: Decimal) -> Decimal:
    if not values:
        raise ValueError('分位计算需要非空样本')
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _band(value: Decimal, history: list[Decimal], minimum: int) -> dict:
    if len(history) < minimum:
        return {'status': 'insufficient_history', 'samples': len(history),
                'minimum_samples': minimum, 'band': None, 'percentile': None}
    p25 = percentile(history, Decimal('0.25'))
    p75 = percentile(history, Decimal('0.75'))
    p90 = percentile(history, Decimal('0.90'))
    band = ('light' if value <= p25 else 'normal' if value <= p75 else
            'extreme' if value > p90 else 'heavy')
    below = sum(item < value for item in history)
    equal = sum(item == value for item in history)
    percentile_rank = Decimal(below) * 100 / Decimal(len(history)) if equal == 0 else (
        Decimal(below) + Decimal(equal) / 2) * 100 / Decimal(len(history))
    return {'status': 'ok', 'samples': len(history), 'band': band,
            'percentile': percentile_rank, 'p25': p25, 'p75': p75, 'p90': p90}


def assess(notional: Decimal, balance: Decimal | None,
           ratio_history: list[Decimal], nominal_history: list[Decimal],
           minimum_samples: int = 20) -> dict:
    if notional <= 0:
        raise ValueError('名义价值必须为正数')
    nominal = _band(notional, nominal_history, minimum_samples)
    if balance is None:
        return {'notional': notional, 'balance': None, 'ratio': None,
                'nominal': nominal,
                'balance_ratio': {'status': 'balance_unavailable', 'band': None}}
    if balance <= 0:
        raise ValueError('带单余额必须为正数')
    ratio = notional / balance
    return {'notional': notional, 'balance': balance, 'ratio': ratio,
            'nominal': nominal,
            'balance_ratio': _band(ratio, ratio_history, minimum_samples)}


def _amount(value: Decimal) -> str:
    return f'{value:,.2f}'


def alert_lines(result: dict, quote_asset: str) -> list[str]:
    """两个指标分别命名，防止名义规模分位被误读为余额占比分位。"""
    labels = {'light': '相对轻仓', 'normal': '常态', 'heavy': '相对重仓', 'extreme': '极端重仓'}
    lines = [f"推算当前周期开仓名义价值：{_amount(result['notional'])} {quote_asset}"]
    nominal = result['nominal']
    if nominal['status'] == 'ok':
        lines.append(
            f"历史名义规模：{labels[nominal['band']]}（P{nominal['percentile']:.1f}；"
            f"{nominal['samples']} 个已平仓周期；不代表余额占比）")
    else:
        lines.append(f"历史名义规模：样本不足 {nominal['minimum_samples']} 个，不判轻重")
    if result['balance'] is None:
        lines.append('名义价值／带单余额：缺少当时余额快照，本次不计算')
        return lines
    ratio = result['ratio']
    lines.extend([
        f"当时带单余额：{_amount(result['balance'])} {quote_asset}",
        f"名义价值／带单余额：{ratio * 100:.2f}%",
    ])
    strength = result['balance_ratio']
    if strength['status'] == 'ok':
        text = labels[strength['band']]
        if strength['band'] == 'extreme':
            text += '（超过 P90）'
        lines.append(f"余额占比强度：{text}（自身历史 {strength['samples']} 个开仓样本）")
    else:
        lines.append(
            f"余额占比强度：有效历史样本 {strength['samples']}／{strength['minimum_samples']}，"
            '暂不判轻重；已开始积累当时余额快照')
    return lines
