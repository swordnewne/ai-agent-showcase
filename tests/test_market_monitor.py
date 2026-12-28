from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from market_monitor.position_strength import alert_lines, assess, is_opening, percentile
from market_monitor.statements import PositionObservation, classify_position


UTC = timezone.utc
NOW = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)


class PositionStrengthTest(unittest.TestCase):
    def test_opening_direction_matrix(self):
        self.assertTrue(is_opening({'side': 'BUY', 'positionSide': 'LONG'}))
        self.assertTrue(is_opening({'side': 'SELL', 'positionSide': 'SHORT'}))
        self.assertFalse(is_opening({'side': 'SELL', 'positionSide': 'LONG'}))
        self.assertFalse(is_opening({'side': 'BUY', 'positionSide': 'SHORT'}))

    def test_percentile_linear_interpolation(self):
        values = [Decimal(n) for n in range(1, 101)]
        self.assertEqual(percentile(values, Decimal('0.25')), Decimal('25.75'))
        self.assertEqual(percentile(values, Decimal('0')), Decimal('1'))
        self.assertEqual(percentile(values, Decimal('1')), Decimal('100'))
        with self.assertRaises(ValueError):
            percentile([], Decimal('0.5'))

    def test_insufficient_history_fail_closed(self):
        history = [Decimal(n) for n in range(1, 10)]
        result = assess(Decimal('1000'), Decimal('10000'), history, history, minimum_samples=20)
        self.assertEqual(result['nominal']['status'], 'insufficient_history')
        self.assertIsNone(result['nominal']['band'])
        self.assertEqual(result['balance_ratio']['band'], None)
        lines = alert_lines(result, 'USDT')
        self.assertTrue(any('样本不足' in line and '不判轻重' in line for line in lines))

    def test_missing_balance_does_not_invent_ratio(self):
        history = [Decimal(n) for n in range(1, 41)]
        result = assess(Decimal('1000'), None, history, history)
        self.assertIsNone(result['ratio'])
        self.assertEqual(result['balance_ratio']['status'], 'balance_unavailable')
        lines = alert_lines(result, 'USDT')
        self.assertTrue(any('缺少当时余额快照' in line for line in lines))
        self.assertFalse(any('余额占比强度：常态' in line for line in lines))

    def test_band_labels_and_extreme_threshold(self):
        nominal_history = [Decimal(100) for _ in range(30)]
        ratio_history = [Decimal('0.1') for _ in range(30)]
        # 构造 P90 以上的极端值：29 个 0.1 加当前样本使 value > p90
        result = assess(Decimal('50000'), Decimal('10000'), ratio_history + [Decimal('0.1')] * 29, nominal_history)
        # ratio = 5，远超 p90=0.1 -> extreme
        self.assertEqual(result['balance_ratio']['band'], 'extreme')
        lines = alert_lines(result, 'USDT')
        self.assertTrue(any('极端重仓（超过 P90）' in line for line in lines))
        self.assertTrue(any('不代表余额占比' in line for line in lines))

    def test_invalid_amounts_rejected(self):
        with self.assertRaises(ValueError):
            assess(Decimal('0'), Decimal('100'), [], [])
        with self.assertRaises(ValueError):
            assess(Decimal('10'), Decimal('0'), [], [])


class PositionStatementTest(unittest.TestCase):
    def obs(self, **kwargs):
        base = dict(symbol='ETHUSDT', side='LONG', notional=Decimal('12000'),
                    source='platform_snapshot', as_of=NOW - timedelta(seconds=30),
                    position_visible=True)
        base.update(kwargs)
        return PositionObservation(**base)

    def test_hidden_position_with_order_inference_is_never_reported(self):
        obs = self.obs(source='operation_stream', position_visible=False)
        result = classify_position('ETHUSDT', obs, NOW)
        self.assertEqual(result['basis'], 'inferred_only')
        self.assertFalse(result['can_claim_current_position'])
        self.assertIn('订单流反推', result['label'])
        self.assertIn('非平台直接持仓', result['label'])

    def test_position_hidden_with_snapshot_source_still_inferred(self):
        obs = self.obs(source='platform_snapshot', position_visible=False)
        result = classify_position('ETHUSDT', obs, NOW)
        self.assertEqual(result['basis'], 'inferred_only')
        self.assertFalse(result['can_claim_current_position'])

    def test_stale_snapshot_not_presented_as_current(self):
        obs = self.obs(as_of=NOW - timedelta(seconds=1200))
        result = classify_position('ETHUSDT', obs, NOW, max_age_seconds=900)
        self.assertEqual(result['basis'], 'reported')
        self.assertEqual(result['freshness'], 'stale')
        self.assertFalse(result['can_claim_current_position'])
        self.assertIn('已过期', result['label'])

    def test_fresh_reported_snapshot_allowed_and_unavailable_distinct(self):
        fresh = classify_position('ETHUSDT', self.obs(), NOW)
        self.assertTrue(fresh['can_claim_current_position'])
        self.assertEqual(fresh['freshness'], 'fresh')
        missing = classify_position('ETHUSDT', None, NOW)
        self.assertEqual(missing['basis'], 'unavailable')
        self.assertFalse(missing['can_claim_current_position'])

    def test_invalid_observations_rejected(self):
        with self.assertRaises(ValueError):
            self.obs(as_of=datetime(2026, 12, 28, 12, 0, 0))
        with self.assertRaises(ValueError):
            self.obs(source='rumor')
        with self.assertRaises(ValueError):
            classify_position('BTCUSDT', self.obs(), NOW)


if __name__ == '__main__':
    unittest.main()
