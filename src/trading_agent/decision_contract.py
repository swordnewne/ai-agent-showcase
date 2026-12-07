"""决策模式与动作的唯一注册表；证据、校验和执行策略共用同一契约。"""
from __future__ import annotations

BASE_ACTIONS = frozenset({'hold', 'open', 'reduce', 'close'})
NULL_SYMBOL_ACTIONS = frozenset({
    'hold', 'cancel', 'cancel_workflow', 'cancel_position_review',
    'arm_timed_review', 'cancel_timed_review',
})
NO_FRACTION_ACTIONS = frozenset({
    'hold', 'update_stop', 'add', 'update_exit', 'arm_entry', 'arm_workflow',
    'cancel_workflow', 'cancel', 'rearm', 'arm_position_review',
    'rearm_position_review', 'cancel_position_review',
    'arm_timed_review', 'cancel_timed_review',
})
EVENT_MODES = frozenset({
    'scheduled', 'timed_review', 'entry_trigger', 'entry_workflow',
    'position_review', 'macro_event',
})


def allowed_actions(*, strategy_mode: str, decision_mode: str = 'scheduled',
                    entry_triggers_enabled: bool = False,
                    entry_workflow_enabled: bool = False,
                    position_review_enabled: bool = False,
                    timed_review_enabled: bool = False) -> list[str]:
    """返回模式允许的动作；宏观事件不开放任何新预案动作。"""
    if decision_mode not in EVENT_MODES:
        raise ValueError(f'未知决策模式：{decision_mode}')
    if decision_mode == 'entry_trigger':
        return ['open', 'hold', 'cancel', 'rearm']
    if decision_mode == 'entry_workflow':
        return ['open', 'add', 'hold', 'cancel_workflow']
    if decision_mode == 'position_review':
        return ['reduce', 'close', 'update_exit', 'hold',
                'rearm_position_review', 'cancel_position_review']
    actions = set(BASE_ACTIONS)
    if strategy_mode == 'laddered_entry':
        actions.add('update_stop')
    if strategy_mode == 'dynamic_exit':
        actions.update({'add', 'update_exit'})
    if decision_mode == 'scheduled' or decision_mode == 'timed_review':
        if strategy_mode == 'dynamic_exit' and entry_triggers_enabled:
            actions.update({'arm_entry', 'cancel'})
        if strategy_mode == 'dynamic_exit' and entry_workflow_enabled:
            actions.update({'arm_workflow', 'cancel_workflow'})
        if strategy_mode == 'dynamic_exit' and position_review_enabled:
            actions.update({'arm_position_review', 'cancel_position_review'})
        if strategy_mode == 'dynamic_exit' and timed_review_enabled:
            actions.update({'arm_timed_review', 'cancel_timed_review'})
    return sorted(actions)
