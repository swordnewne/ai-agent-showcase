from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from trading_agent.decision_lifecycle import DecisionLifecycle


class DecisionLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.states = []
        self.model_calls = 0
        self.executions = 0

        def persist(decision_id, slot, status, *args, **kwargs):
            self.states.append(status)

        def complete(evidence, request):
            self.model_calls += 1
            return {'decision': {'action': 'hold'}, 'response': {'fixture': True}}

        def execute(decision_id, slot, decision, timestamp_ms):
            self.executions += 1
            return {'status': 'completed', 'decision': decision}

        self.lifecycle = DecisionLifecycle(
            persist=persist, complete=complete,
            validate=lambda raw, evidence: raw,
            fail=lambda decision_id, slot, *args: {
                'status': 'failed', 'error': str(args[-2])},
            execute=execute,
            result=lambda decision_id, duplicate=False: {
                'status': 'duplicate' if duplicate else 'validated'},
        )

    def test_new_decision_persists_each_boundary(self):
        result = self.lifecycle.run(
            decision_id='d1', slot=1, timestamp_ms=100,
            prepare=lambda: {'fixture': True})
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(
            self.states, ['requesting', 'response_received', 'validated'])
        self.assertEqual(self.model_calls, 1)
        self.assertEqual(self.executions, 1)

    def test_unknown_model_result_fails_without_retry(self):
        existing = {
            'decision_id': 'd2', 'status': 'requesting',
            'evidence_json': '{}', 'request_json': '{}',
            'response_json': '{}', 'raw_decision_json': None,
        }
        result = self.lifecycle.run(
            decision_id='ignored', slot=2, timestamp_ms=200, existing=existing)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(self.model_calls, 0)
        self.assertEqual(self.executions, 0)

    def test_saved_response_resumes_validation_without_model_call(self):
        existing = {
            'decision_id': 'd3', 'status': 'response_received',
            'evidence_json': '{"fixture":true}', 'request_json': '{}',
            'response_json': '{"fixture":true}',
            'raw_decision_json': json.dumps({'action': 'hold'}),
        }
        result = self.lifecycle.run(
            decision_id='ignored', slot=3, timestamp_ms=300, existing=existing)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(self.model_calls, 0)
        self.assertEqual(self.states, ['validated'])

    def test_validated_decision_reuses_execution_identity(self):
        existing = {
            'decision_id': 'd4', 'status': 'validated',
            'decision_json': '{"action":"hold"}',
        }
        result = self.lifecycle.run(
            decision_id='new-id-forbidden', slot=4, timestamp_ms=400,
            existing=existing)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(self.model_calls, 0)
        self.assertEqual(self.executions, 1)


if __name__ == '__main__':
    unittest.main()
