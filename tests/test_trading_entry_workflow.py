from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / 'src'
sys.path.insert(0, str(SRC))

from trading_agent.entry_workflow import EntryWorkflow, EntryWorkflowError

D = Decimal
NOW = 1_800_000_000_000


def plan(mode='zone_wait', batches=1):
    trigger_mode = mode in {'breakout_follow', 'failed_rebound'}
    return {
        'symbol': 'BTCUSDT', 'position_side': 'LONG', 'mode': mode,
        'zone_low': '99', 'zone_high': '101', 'ttl_seconds': 600,
        'entry_logic': '回踩结构区域后复核', 'invalidation': '最新结构失效则拒绝',
        'batches': batches,
        'trigger_price': ('103' if mode == 'failed_rebound' else '101') if trigger_mode else None,
        'condition': 'above' if trigger_mode else None,
        'require_closed_candle': mode in {'candle_close', 'failed_rebound'},
        'rejection_price': '102' if mode == 'failed_rebound' else None,
        'risk': {'max_total_margin': '4', 'max_total_risk_fraction': '0.01',
                 'batch_margin_weights': ['0.5', '0.5'] if batches == 2 else ['1']},
    }


def quote(price='100', *, symbol='BTCUSDT', closed=False, ms=NOW + 1000,
          closed_price=None, closed_ms=None):
    return SimpleNamespace(symbol=symbol, bid=D(price), ask=D(price),
                           observed_ms=ms, closed_candle=closed,
                           closed_candle_price=(D(str(closed_price)) if closed_price is not None
                                                else D(price) if closed else None),
                           closed_candle_close_time=closed_ms)


class FakeDecision:
    def __init__(self):
        self.calls = []
        self.persisted = {}
        self.action = 'open'

    def review(self, review, spec):
        self.calls.append(review['review_id'])
        if review['decision_id'] in self.persisted:
            return self.persisted[review['decision_id']]
        action = self.action if int(review['batch']) == 1 else (
            'add' if self.action == 'open' else self.action)
        result = {'status': 'validated', 'decision_id': review['decision_id'],
                  'decision': {'action': action, 'symbol': spec['symbol'],
                               'position_side': spec['position_side'], 'margin': D('4'),
                               'exit_plan': {'stop_price': '98', 'target_price': '104'}}}
        self.persisted[review['decision_id']] = result
        return result


class FakeGuard:
    def __init__(self):
        self.calls = []

    def review(self, spec, review, decision):
        allowed = D(spec['risk']['max_total_margin']) * D(
            spec['risk']['batch_margin_weights'][review['batch'] - 1])
        self.calls.append((review['batch'], allowed))
        return dict(decision, margin=min(D(str(decision['margin'])), allowed))


class FakeExecution:
    def __init__(self):
        self.states = {}
        self.calls = []
        self.crash_after_write = False

    def submit(self, review, decision):
        fingerprint = review['execution_fingerprint']
        if fingerprint in self.states:
            return dict(self.states[fingerprint])
        state = {'status': 'pending', 'executed_qty': '0',
                 'order_id': 'order-' + str(len(self.states) + 1),
                 'margin': format(D(str(decision['margin'])), 'f')}
        self.states[fingerprint] = state
        self.calls.append((fingerprint, decision))
        if self.crash_after_write:
            raise RuntimeError('模拟写结果未知')
        return dict(state)

    def order_state(self, fingerprint):
        return self.states.get(fingerprint, {'status': 'missing', 'executed_qty': '0'})


class EntryWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.decision = FakeDecision()
        self.execution = FakeExecution()
        self.guard = FakeGuard()
        self.workflow = EntryWorkflow(
            self.conn, decision=self.decision, market=SimpleNamespace(),
            execution=self.execution, account_guard=self.guard)
        self.now = NOW + 1000

    def arm(self, spec=None):
        return self.workflow.arm({
            'entry_workflow': spec or plan(), 'symbols': ('BTCUSDT',),
            'source_decision_id': 'scheduled-1', 'timestamp_ms': NOW})

    def tick(self, value=None):
        self.now += 1000
        with patch('trading_agent.entry_workflow.time.time', return_value=self.now / 1000):
            return self.workflow.on_quote(value or quote(ms=self.now), self.now)

    def review(self):
        with patch('trading_agent.entry_workflow.time.time', return_value=self.now / 1000):
            return self.workflow.review_next('test-worker')

    def test_zone_is_wakeup_not_order_and_duplicate_ticks_are_idempotent(self):
        self.arm()
        self.assertIsNone(self.tick(quote('102', ms=self.now)))
        self.assertEqual(self.decision.calls, [])
        reached = self.tick(quote('100', ms=self.now))
        self.assertIsNotNone(reached)
        self.assertEqual(self.execution.calls, [])
        self.assertIsNone(self.tick(quote('100', ms=self.now)))
        result = self.review()
        self.assertEqual(result['execution']['status'], 'pending')
        self.assertEqual(self.workflow.status()['active']['status'], 'waiting_fill')
        self.assertEqual(len(self.decision.calls), 1)
        self.assertIsNone(self.review())

    def test_direct_candle_and_breakout_contracts(self):
        direct = plan('direct_limit')
        self.arm(direct)
        self.assertIsNotNone(self.workflow.store.active())
        self.assertEqual(self.workflow.store.active()['status'], 'review_pending')
        self.assertEqual(self.decision.calls, [])

    def test_candle_requires_closed_candle(self):
        self.arm(plan('candle_close'))
        self.assertIsNone(self.tick(quote('100', closed=False, ms=self.now)))
        self.assertIsNotNone(self.tick(quote('100', closed=True, ms=self.now)))

    def test_candle_close_uses_close_price_not_live_zone_touch(self):
        self.arm(plan('candle_close'))
        self.assertIsNone(self.tick(quote(
            '100', closed=True, closed_price='102', ms=self.now)))
        reached = self.tick(quote(
            '102', closed=True, closed_price='100', ms=self.now))
        self.assertIsNotNone(reached)
        trigger = json.loads(reached['trigger_json'])
        self.assertEqual(trigger['closed_candle_price'], '100')
        self.assertEqual(trigger['ask'], '102')

    def test_breakout_does_not_require_being_inside_zone(self):
        self.arm(plan('breakout_follow'))
        self.assertIsNone(self.tick(quote('100.5', ms=self.now)))
        self.assertIsNotNone(self.tick(quote('102', ms=self.now)))

    def test_failed_rebound_requires_new_closed_break_without_zone_touch(self):
        self.workflow.market = SimpleNamespace(quote=lambda symbol: quote('102.5'))
        armed = self.arm(plan('failed_rebound'))
        self.assertEqual(armed['active']['plan']['rejection_price'], '102')
        self.assertEqual(self.decision.calls, [])
        # 布置前的旧收盘、布置后的未收盘突破都不能唤醒复核。
        self.assertIsNone(self.tick(quote(
            '103', closed=True, closed_ms=NOW - 1, ms=self.now)))
        self.assertIsNone(self.tick(quote(
            '103', closed=False, closed_ms=NOW + 1000, ms=self.now)))
        reached = self.tick(quote(
            '103', closed=True, closed_ms=NOW + 2000, ms=self.now))
        self.assertIsNotNone(reached)
        self.assertEqual(json.loads(reached['trigger_json'])['closed_candle_close_time'],
                         NOW + 2000)

    def test_failed_rebound_short_extreme_cross_invalidates_without_order(self):
        spec = plan('failed_rebound')
        spec.update({'position_side': 'SHORT', 'condition': 'below',
                     'zone_low': '100', 'zone_high': '102',
                     'rejection_price': '99', 'trigger_price': '98'})
        self.workflow.market = SimpleNamespace(quote=lambda symbol: quote('98.5'))
        self.arm(spec)
        self.assertIsNone(self.tick(quote('99', closed=True,
                                          closed_ms=NOW + 1000, ms=self.now)))
        self.assertIsNone(self.workflow.status()['active'])
        resolved = self.workflow.status()['recent_resolved'][0]
        self.assertEqual(resolved['status'], 'cancelled')
        self.assertEqual(resolved['resolution'],
                         'structure_invalidated: failed_rebound_extreme_crossed')
        self.assertEqual(self.decision.calls, [])
        self.assertEqual(self.execution.calls, [])

    def test_failed_rebound_rejects_bad_structure_and_stale_market(self):
        invalid = plan('failed_rebound')
        invalid['condition'] = 'below'
        with self.assertRaisesRegex(EntryWorkflowError, '破位方向'):
            self.arm(invalid)
        invalid = plan('failed_rebound')
        invalid['rejection_price'] = '100'
        with self.assertRaisesRegex(EntryWorkflowError, 'zone_high<rejection<trigger'):
            self.arm(invalid)
        invalid = plan('failed_rebound')
        invalid['require_closed_candle'] = False
        with self.assertRaisesRegex(EntryWorkflowError, '不得关闭'):
            self.arm(invalid)
        for stale_price in ('101.5', '103'):
            with self.subTest(stale_price=stale_price):
                self.workflow.market = SimpleNamespace(
                    quote=lambda symbol, price=stale_price: quote(price))
                with self.assertRaisesRegex(EntryWorkflowError,
                                            'failed_rebound_structure_stale'):
                    self.arm(plan('failed_rebound'))

    def test_failed_rebound_transition_preserves_cooldown_and_reports_chase_advisory(self):
        initial = plan()
        initial['position_side'] = 'SHORT'
        self.workflow.arm({'entry_workflow': initial, 'symbols': ('BTCUSDT',),
                           'source_decision_id': 'scheduled-zone', 'timestamp_ms': NOW})
        self.workflow.cancel('agent_cancel: 原区域未到但反抽提前失败', NOW + 1)
        failed = plan('failed_rebound')
        failed.update({'position_side': 'SHORT', 'condition': 'below',
                       'zone_low': '100', 'zone_high': '102',
                       'rejection_price': '99', 'trigger_price': '98'})
        self.workflow.market = SimpleNamespace(quote=lambda symbol: quote('98.5'))
        with self.assertRaisesRegex(EntryWorkflowError, 'entry_workflow_rearm_cooldown'):
            self.workflow.arm({'entry_workflow': failed, 'symbols': ('BTCUSDT',),
                               'source_decision_id': 'scheduled-failed-early',
                               'timestamp_ms': NOW + 899999})
        armed = self.workflow.arm({
            'entry_workflow': failed, 'symbols': ('BTCUSDT',),
            'source_decision_id': 'scheduled-failed', 'timestamp_ms': NOW + 900001})
        self.assertEqual(armed['active']['plan']['mode'], 'failed_rebound')

        self.workflow.cancel('agent_cancel: 再次评估', NOW + 900002)
        chasing = dict(failed, trigger_price='97')
        armed = self.workflow.arm({
            'entry_workflow': chasing, 'symbols': ('BTCUSDT',),
            'source_decision_id': 'scheduled-failed-chase',
            'timestamp_ms': NOW + 1800002})
        self.assertEqual(armed['active']['plan']['trigger_price'], '97')
        advisory = armed['rearm_advisory']
        self.assertTrue(advisory['detected'])
        self.assertEqual(advisory['enforcement'], 'advisory_only')
        self.assertEqual(advisory['previous_reference_price'], '98')
        self.assertEqual(advisory['new_reference_price'], '97')

    def test_ttl_and_hold_never_create_order(self):
        self.arm()
        self.now = NOW + 600001
        self.assertIsNone(self.tick(quote('100', ms=self.now)))
        self.assertIsNone(self.workflow.status()['active'])
        self.assertEqual(self.decision.calls, [])

        other = EntryWorkflow(self.conn, decision=self.decision,
                              market=SimpleNamespace(), execution=self.execution,
                              account_guard=self.guard)
        other.arm({'entry_workflow': plan(), 'symbols': ('BTCUSDT',),
                   'source_decision_id': 'scheduled-2', 'timestamp_ms': self.now + 1})
        self.decision.action = 'hold'
        self.now += 1000
        other.on_quote(quote('100', ms=self.now), self.now)
        with patch('trading_agent.entry_workflow.time.time', return_value=self.now / 1000):
            result = other.review_next('test-worker')
        self.assertEqual(result['execution']['status'], 'held')
        self.assertEqual(self.execution.calls, [])

    def test_hold_rearms_same_plan_only_at_next_candle_boundary(self):
        spec = plan()
        spec['ttl_seconds'] = 1800
        plan_id = self.arm(spec)['active']['plan_id']
        self.tick()
        self.decision.action = 'hold'
        result = self.review()
        self.assertEqual(result['execution']['reason'], 'agent_hold_rearmed')
        active = self.workflow.status()['active']
        self.assertEqual(active['status'], 'armed')
        self.assertEqual(active['plan_id'], plan_id)
        next_review = active['review_not_before_ms']
        self.assertEqual(next_review, (self.now // 900000 + 1) * 900000)
        self.assertEqual(active['expire_ms'], NOW + 1800000)

        self.assertIsNone(self.tick())
        self.assertEqual(len(self.decision.calls), 1)
        self.now = next_review - 1000
        reached = self.tick()
        self.assertIsNotNone(reached)
        self.assertNotEqual(reached['review_id'], result['review_id'])
        self.decision.action = 'open'
        opened = self.review()
        self.assertEqual(opened['execution']['status'], 'pending')
        self.assertEqual(len(self.decision.calls), 2)
        self.assertEqual(len(self.execution.calls), 1)

    def test_review_cancel_closes_invalidated_plan_without_order(self):
        self.arm()
        self.tick()
        self.decision.action = 'cancel_workflow'
        result = self.review()
        self.assertEqual(result['execution']['status'], 'cancelled')
        self.assertIsNone(self.workflow.status()['active'])
        plan_row = self.conn.execute('SELECT status,resolution FROM entry_workflow_plans').fetchone()
        self.assertEqual(plan_row['status'], 'cancelled')
        self.assertTrue(plan_row['resolution'].startswith('agent_cancel:'))
        self.assertEqual(self.execution.calls, [])

    def test_first_partial_fill_arms_second_and_zero_fill_does_not(self):
        self.arm(plan(batches=2))
        self.tick()
        first = self.review()
        first_fp = first['execution']['order_id']
        first_fingerprint = first['review_id']
        state = next(iter(self.execution.states.values()))
        state.update({'status': 'expired', 'executed_qty': '0.2'})
        self.assertIsNone(self.review())
        active = self.workflow.status()['active']
        self.assertEqual(active['current_batch'], 2)
        self.assertEqual(active['status'], 'armed')
        self.tick()
        second = self.review()
        self.assertEqual(second['decision']['action'], 'add')
        self.assertEqual([item[0] for item in self.guard.calls], [1, 2])
        self.assertEqual([D(str(item[1]['margin'])) for item in self.execution.calls],
                         [D('2'), D('2')])
        self.execution.states[second['review_id'] if False else
                              list(self.execution.states)[1]].update(
                                  {'status': 'filled', 'executed_qty': '0.2'})
        self.assertIsNone(self.review())
        self.assertIsNone(self.workflow.status()['active'])

    def test_first_zero_fill_never_arms_second_budget(self):
        self.arm(plan(batches=2))
        self.tick()
        self.review()
        next(iter(self.execution.states.values())).update(
            {'status': 'expired', 'executed_qty': '0'})
        self.assertIsNone(self.review())
        self.assertIsNone(self.workflow.status()['active'])
        self.assertEqual(len(self.decision.calls), 1)

    def test_restart_before_order_rechecks_current_risk_without_model_replay(self):
        self.arm()
        self.tick()
        with patch.object(self.execution, 'submit',
                          side_effect=KeyboardInterrupt('模拟下单前进程退出')):
            with self.assertRaises(KeyboardInterrupt):
                self.review()
        self.assertEqual(len(self.decision.calls), 1)
        self.assertEqual(len(self.guard.calls), 1)
        self.assertEqual(self.execution.states, {})

        self.now += 301000
        recovered = self.workflow.recover('recovered-worker')
        self.assertEqual(recovered['execution']['status'], 'pending')
        self.assertEqual(len(self.decision.calls), 1)
        self.assertEqual(len(self.guard.calls), 2)
        self.assertEqual(len(self.execution.calls), 1)

    def test_restart_reuses_decision_and_fingerprint_after_unknown_write(self):
        self.execution.crash_after_write = True
        self.arm()
        self.tick()
        # 当前实现必须先暴露失败；后续修正后此测试验证同指纹恢复且不重复模型。
        self.review()
        self.execution.crash_after_write = False
        self.now += 301000
        recovered = self.workflow.recover('recovered-worker')
        self.assertNotEqual(recovered.get('status'), 'failed')
        self.assertEqual(len(self.decision.calls), 1)
        self.assertEqual(len(self.execution.calls), 1)
        self.assertEqual(len(self.execution.states), 1)

    def test_stream_and_rest_competition_only_enqueue_one_review(self):
        self.arm()
        self.now += 1000
        first = self.workflow.on_quote(quote('100', ms=self.now), self.now)
        second = self.workflow.on_quote(quote('100', ms=self.now + 1), self.now + 1)
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        count = self.conn.execute('SELECT COUNT(*) FROM entry_workflow_reviews').fetchone()[0]
        self.assertEqual(count, 1)

    def test_active_plan_requires_explicit_cancel_without_silent_replacement(self):
        self.arm()
        changed = plan()
        changed.update({'zone_low': '97', 'zone_high': '99'})
        with self.assertRaisesRegex(
                EntryWorkflowError, 'entry_workflow_active_requires_keep_or_cancel'):
            self.workflow.arm({
                'entry_workflow': changed, 'symbols': ('BTCUSDT',),
                'source_decision_id': 'scheduled-2', 'timestamp_ms': NOW + 900000})
        active = self.workflow.status()['active']
        self.assertEqual(active['plan']['zone_low'], '99')
        self.assertEqual(active['plan']['zone_high'], '101')
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM entry_workflow_plans WHERE resolution='replaced_by_new_workflow'"
        ).fetchone()[0], 0)
        cancelled = self.workflow.cancel('agent_cancel: 结构失效', NOW + 900001)
        self.assertTrue(cancelled['cancelled'])
        with self.assertRaisesRegex(EntryWorkflowError, 'entry_workflow_rearm_cooldown'):
            self.workflow.arm({
                'entry_workflow': changed, 'symbols': ('BTCUSDT',),
                'source_decision_id': 'scheduled-3', 'timestamp_ms': NOW + 900002})

    def test_long_upward_rearm_after_cooldown_is_advisory_only(self):
        self.arm()
        self.workflow.cancel('agent_cancel: 重新评估', NOW + 1)
        chasing = plan()
        chasing.update({'zone_low': '100', 'zone_high': '102'})
        armed = self.workflow.arm({
            'entry_workflow': chasing, 'symbols': ('BTCUSDT',),
            'source_decision_id': 'scheduled-long-chase',
            'timestamp_ms': NOW + 900001})
        advisory = armed['rearm_advisory']
        self.assertEqual(armed['active']['plan']['zone_low'], '100')
        self.assertEqual(advisory['enforcement'], 'advisory_only')
        self.assertEqual(advisory['previous_reference_price'], '100')
        self.assertEqual(advisory['new_reference_price'], '101')

        self.workflow.cancel('agent_cancel: 再次评估', NOW + 900002)
        better = plan()
        better.update({'zone_low': '98', 'zone_high': '100'})
        armed = self.workflow.arm({
            'entry_workflow': better, 'symbols': ('BTCUSDT',),
            'source_decision_id': 'scheduled-long-better',
            'timestamp_ms': NOW + 1800002})
        self.assertEqual(armed['active']['plan']['zone_low'], '98')
        self.assertIsNone(armed['rearm_advisory'])

    def test_short_downward_rearm_after_cooldown_is_advisory_only(self):
        initial = plan()
        initial['position_side'] = 'SHORT'
        self.arm(initial)
        self.workflow.cancel('agent_cancel: 重新评估', NOW + 1)
        chasing = plan()
        chasing.update({'position_side': 'SHORT', 'zone_low': '98', 'zone_high': '100'})
        armed = self.workflow.arm({
            'entry_workflow': chasing, 'symbols': ('BTCUSDT',),
            'source_decision_id': 'scheduled-short-chase',
            'timestamp_ms': NOW + 900001})
        advisory = armed['rearm_advisory']
        self.assertEqual(armed['active']['plan']['zone_high'], '100')
        self.assertEqual(advisory['enforcement'], 'advisory_only')
        self.assertEqual(advisory['previous_reference_price'], '100')
        self.assertEqual(advisory['new_reference_price'], '99')

        self.workflow.cancel('agent_cancel: 再次评估', NOW + 900002)
        better = plan()
        better.update({'position_side': 'SHORT', 'zone_low': '100', 'zone_high': '102'})
        armed = self.workflow.arm({
            'entry_workflow': better, 'symbols': ('BTCUSDT',),
            'source_decision_id': 'scheduled-short-better',
            'timestamp_ms': NOW + 1800002})
        self.assertEqual(armed['active']['plan']['zone_high'], '102')
        self.assertIsNone(armed['rearm_advisory'])


if __name__ == '__main__':
    unittest.main()
