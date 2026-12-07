from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from trading_agent.timed_review import (
    TimedReviewPolicyError, TimedReviewTriggerStore, burst_eligibility,
    normalize_timed_review_trigger)

NOW = 1_800_000_000_000


def plan(urgency='normal'):
    return normalize_timed_review_trigger({
        'review_after_seconds': 300, 'urgency': urgency,
        'review_logic': '复核合成结构是否延续',
        'invalidation': '结构失效或不再需要复核',
    })


class TimedReviewTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.store = TimedReviewTriggerStore(self.conn, {
            'normal_cooldown_seconds': 1800,
            'normal_rolling_24h_limit': 6,
            'burst_max_reviews': 3,
            'burst_window_seconds': 3600,
            'burst_windows_24h_limit': 2,
            'hard_rolling_24h_limit': 24,
        })
        self.eligible = {'eligible': True, 'reasons': ['active_entry_workflow']}

    def tearDown(self):
        self.conn.close()

    def test_normal_review_is_one_shot_and_cooled_down(self):
        armed = self.store.arm(plan(), 'd1', NOW, eligibility={'eligible': False})
        self.assertEqual(armed['status'], 'armed')
        duplicate = self.store.arm(plan(), 'd1', NOW, eligibility={'eligible': False})
        self.assertEqual(duplicate['trigger_id'], armed['trigger_id'])
        due = self.store.mark_due(NOW + 300_000)
        self.assertEqual(due['status'], 'triggered')
        self.assertIsNone(self.store.mark_due(NOW + 301_000))
        self.store.resolve(armed['trigger_id'], 'hold', NOW + 302_000)
        with self.assertRaisesRegex(TimedReviewPolicyError, 'normal_cooldown'):
            self.store.arm(plan(), 'd2', NOW + 303_000,
                           eligibility={'eligible': False})

    def test_burst_can_continue_without_normal_cooldown(self):
        current = self.store.arm(plan('burst'), 'b1', NOW, eligibility=self.eligible)
        for sequence in (2, 3):
            current = self.store.mark_due(NOW + (sequence - 1) * 300_000)
            self.assertEqual(current['status'], 'triggered')
            current = self.store.arm(
                plan('burst'), f'b{sequence}', NOW + (sequence - 1) * 300_000,
                eligibility=self.eligible, timed_review={'trigger_id': current['trigger_id']})
            self.assertEqual(current['burst_sequence'], sequence)
        self.store.mark_due(NOW + 900_000)
        with self.assertRaisesRegex(TimedReviewPolicyError, 'burst_cooldown'):
            self.store.arm(
                plan('burst'), 'b4', NOW + 900_000, eligibility=self.eligible,
                timed_review={'trigger_id': current['trigger_id']})

    def test_burst_requires_local_evidence(self):
        with self.assertRaisesRegex(TimedReviewPolicyError, 'not_eligible'):
            self.store.arm(plan('burst'), 'b0', NOW, eligibility={'eligible': False})

    def test_eligibility_uses_position_workflow_or_volatility(self):
        evidence = {'market': {'symbols': {'BTCUSDT': {'kline_analysis': {'15m': {
            'last_completed_change_pct': '0.8', 'boll20': {'bandwidth_pct': '1.2'}}}}}}}
        result = burst_eligibility(evidence, {}, actual_position_present=False)
        self.assertTrue(result['eligible'])
        self.assertIn('BTCUSDT_15m_change_threshold', result['reasons'])


if __name__ == '__main__':
    unittest.main()
