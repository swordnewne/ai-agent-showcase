from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from trading_agent.decision_contract import allowed_actions


class DecisionContractTest(unittest.TestCase):
    def test_entry_review_cannot_arm_another_plan(self):
        actions = allowed_actions(
            strategy_mode='dynamic_exit', decision_mode='entry_workflow',
            entry_workflow_enabled=True)
        self.assertCountEqual(actions, ['add', 'cancel_workflow', 'hold', 'open'])

    def test_position_review_cannot_open_or_add(self):
        actions = allowed_actions(
            strategy_mode='dynamic_exit', decision_mode='position_review',
            position_review_enabled=True)
        self.assertNotIn('open', actions)
        self.assertNotIn('add', actions)
        self.assertIn('update_exit', actions)

    def test_macro_event_does_not_unlock_planning_actions(self):
        actions = allowed_actions(
            strategy_mode='dynamic_exit', decision_mode='macro_event',
            entry_workflow_enabled=True, timed_review_enabled=True)
        self.assertNotIn('arm_workflow', actions)
        self.assertNotIn('arm_timed_review', actions)

    def test_unknown_mode_fails_closed(self):
        with self.assertRaises(ValueError):
            allowed_actions(strategy_mode='dynamic_exit', decision_mode='unknown')


if __name__ == '__main__':
    unittest.main()
