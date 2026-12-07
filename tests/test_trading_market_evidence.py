from __future__ import annotations

import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from trading_agent.market_evidence import (
    EvidenceMappingError, map_reference_level, reference_capability)


class MarketEvidenceTest(unittest.TestCase):
    def test_same_time_ratio_mapping_preserves_evidence(self):
        result = map_reference_level(
            reference_level='26000', reference_price='25000', execution_price='600',
            reference_time_ms=10_000, execution_time_ms=11_000)
        self.assertEqual(result['mapped_execution_level'], Decimal('624'))
        self.assertEqual(result['method'], 'same_time_ratio')
        self.assertFalse(result['fixed_cross_day_multiplier'])

    def test_stale_reference_is_rejected(self):
        with self.assertRaisesRegex(EvidenceMappingError, '同一时点'):
            map_reference_level(
                reference_level='26000', reference_price='25000', execution_price='600',
                reference_time_ms=10_000, execution_time_ms=50_000)

    def test_invalid_price_and_boolean_time_fail_closed(self):
        with self.assertRaises(EvidenceMappingError):
            map_reference_level(
                reference_level='0', reference_price='25000', execution_price='600',
                reference_time_ms=10_000, execution_time_ms=10_000)
        with self.assertRaises(EvidenceMappingError):
            map_reference_level(
                reference_level='26000', reference_price='25000', execution_price='600',
                reference_time_ms=True, execution_time_ms=10_000)

    def test_missing_reference_indicators_are_explicit(self):
        capability = reference_capability()
        self.assertFalse(capability['volume_available'])
        self.assertFalse(capability['open_interest_available'])
        self.assertFalse(capability['allow_fabrication'])


if __name__ == '__main__':
    unittest.main()
