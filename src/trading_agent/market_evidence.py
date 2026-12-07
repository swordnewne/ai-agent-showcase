"""QQQUSDT 执行证据与 NQ 参考证据之间的显式映射。

只允许使用同一时点附近的百分比映射；不保存或跨日复用固定价格系数。
参考源没有成交量或持仓量时，调用方必须保留缺失状态，不能用执行源数据冒充。
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation


class EvidenceMappingError(ValueError):
    """参考证据不足以形成合法映射。"""


def _positive(value, field: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise EvidenceMappingError(f'{field} 必须是有限正数')
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise EvidenceMappingError(f'{field} 不可解析') from exc
    if not number.is_finite() or number <= 0:
        raise EvidenceMappingError(f'{field} 必须是有限正数')
    return number


def map_reference_level(*, reference_level, reference_price, execution_price,
                        reference_time_ms: int, execution_time_ms: int,
                        max_skew_ms: int = 30_000) -> dict:
    """把 NQ 参考价位映射到 QQQUSDT 当前价格尺度，并保留全部输入证据。"""
    level = _positive(reference_level, 'reference_level')
    reference = _positive(reference_price, 'reference_price')
    execution = _positive(execution_price, 'execution_price')
    values = (reference_time_ms, execution_time_ms, max_skew_ms)
    if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
        raise EvidenceMappingError('时间戳和最大时间差必须是整数毫秒')
    if reference_time_ms < 0 or execution_time_ms < 0 or max_skew_ms < 0:
        raise EvidenceMappingError('时间戳和最大时间差不得为负数')
    skew = abs(execution_time_ms - reference_time_ms)
    if skew > max_skew_ms:
        raise EvidenceMappingError('参考证据与执行证据不是同一时点')
    mapped = execution * level / reference
    return {
        'method': 'same_time_ratio',
        'reference_symbol': 'NQ',
        'execution_symbol': 'QQQUSDT',
        'reference_level': level,
        'reference_price': reference,
        'execution_price': execution,
        'mapped_execution_level': mapped,
        'time_skew_ms': skew,
        'max_skew_ms': max_skew_ms,
        'fixed_cross_day_multiplier': False,
    }


def reference_capability(*, volume_available: bool = False,
                         open_interest_available: bool = False) -> dict:
    """显式声明参考源能力；缺失指标只能由 QQQUSDT 自身数据补充。"""
    if not isinstance(volume_available, bool) \
            or not isinstance(open_interest_available, bool):
        raise EvidenceMappingError('参考源能力标记必须是布尔值')
    return {
        'volume_available': volume_available,
        'open_interest_available': open_interest_available,
        'fallback': 'use_execution_symbol_evidence_or_disclose_missing',
        'allow_fabrication': False,
    }
