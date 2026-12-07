#!/usr/bin/env python3
"""使用合成数据演示公开核心；不访问网络，不创建订单。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from decision_contract import allowed_actions
from decision_lifecycle import DecisionLifecycle
from market_evidence import map_reference_level, reference_capability


def main() -> None:
    actions = allowed_actions(
        strategy_mode='dynamic_exit', decision_mode='scheduled',
        entry_triggers_enabled=True, entry_workflow_enabled=True,
        position_review_enabled=True, timed_review_enabled=True)

    states = []

    def persist(decision_id, slot, status, *args, **kwargs):
        states.append(status)

    lifecycle = DecisionLifecycle(
        persist=persist,
        complete=lambda evidence, request: {
            'decision': {'action': 'hold', 'reason': '合成证据不足'},
            'response': {'fixture': True},
        },
        validate=lambda raw, evidence: raw,
        fail=lambda decision_id, slot, *args: {'status': 'failed'},
        execute=lambda decision_id, slot, decision, timestamp_ms: {
            'status': 'completed', 'execution': 'none', 'decision': decision},
        result=lambda decision_id, duplicate=False: {
            'status': 'duplicate' if duplicate else 'validated'},
    )
    decision = lifecycle.run(
        decision_id='demo-hold', slot=1, timestamp_ms=1_800_000_000_000,
        prepare=lambda: {'market_profile': 'us_index_qqq', 'fixture': True})

    mapped = map_reference_level(
        reference_level='26000', reference_price='25900', execution_price='600',
        reference_time_ms=1_800_000_000_000,
        execution_time_ms=1_800_000_001_000)

    print(json.dumps({
        'allowed_scheduled_actions': actions,
        'decision': decision,
        'persisted_states': states,
        'reference_mapping': {key: str(value) for key, value in mapped.items()},
        'reference_capabilities': reference_capability(),
        'network_access': False,
        'orders_submitted': 0,
    }, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
