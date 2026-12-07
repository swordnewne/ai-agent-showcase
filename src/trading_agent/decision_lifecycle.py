"""普通与工作流决策共用的持久化生命周期；端口由 AutonomousAgent 注入。"""
from __future__ import annotations

import json
from collections.abc import Callable


class DecisionPreparationError(ValueError):
    """证据已构造但未通过硬门槛；失败报告仍须保存完整审计证据。"""

    def __init__(self, message: str, evidence: dict):
        super().__init__(message)
        self.evidence = evidence


class DecisionLifecycle:
    """隐藏请求、响应、校验、恢复与执行交接，交易规则留在策略端口。

    requesting 恢复永远失败关闭；response_received 可离线校验；validated 是否
    可执行由调用方明确决定。任何恢复路径都不会暗中再次请求模型。
    """

    def __init__(self, *, persist: Callable, complete: Callable,
                 validate: Callable, fail: Callable, execute: Callable,
                 result: Callable, model_request_started: Callable | None = None):
        self.persist = persist
        self.complete = complete
        self.validate = validate
        self.fail = fail
        self.execute = execute
        self.result = result
        self.model_request_started = model_request_started or (lambda: None)

    @staticmethod
    def _load(row, field, default=None):
        value = row[field]
        return json.loads(value) if value else default

    def run(self, *, decision_id: str, slot: int, timestamp_ms: int,
            existing=None, prepare: Callable | None = None,
            request_metadata: dict | Callable | None = None,
            defer_execution: bool = False, retry_replay_failure: bool = False,
            validated_execution_unknown: bool = False,
            on_error: Callable | None = None) -> dict:
        timestamp_ms = int(timestamp_ms)
        evidence = request_record = response_record = {}
        raw_decision = None
        resume_response = False

        if existing is not None:
            decision_id = existing['decision_id']
            status = existing['status']
            if status == 'validated' and existing['decision_json']:
                if validated_execution_unknown:
                    error = RuntimeError('事件复核执行结果未知，失败关闭且禁止重复执行')
                    return self.fail(
                        decision_id, slot, self._load(existing, 'evidence_json', {}),
                        self._load(existing, 'request_json', {}),
                        self._load(existing, 'response_json', {}),
                        self._load(existing, 'raw_decision_json'), error, timestamp_ms)
                if defer_execution:
                    return self.result(decision_id, duplicate=True)
                return self.execute(
                    decision_id, slot, self._load(existing, 'decision_json'), timestamp_ms)
            if status == 'requesting':
                error = RuntimeError('模型请求在持久化响应前中断，结果未知，禁止盲目重试')
                return self.fail(
                    decision_id, slot, self._load(existing, 'evidence_json', {}),
                    self._load(existing, 'request_json', {}),
                    self._load(existing, 'response_json', {}),
                    self._load(existing, 'raw_decision_json'), error, timestamp_ms)
            if status == 'response_received':
                resume_response = True
                evidence = self._load(existing, 'evidence_json', {})
                request_record = self._load(existing, 'request_json', {})
                response_record = self._load(existing, 'response_json', {})
                raw_decision = self._load(existing, 'raw_decision_json')
            elif not retry_replay_failure:
                return self.result(decision_id, duplicate=True)

        try:
            if not resume_response:
                if prepare is None:
                    raise ValueError('新决策必须提供证据准备端口')
                evidence = prepare()
                metadata = request_metadata(evidence) if callable(request_metadata) \
                    else (request_metadata or {})
                request_record = {
                    **metadata,
                    'retried_failed_replay_slot': bool(retry_replay_failure),
                }
                # 先落 requesting，再进入结果未知的模型边界。
                self.persist(decision_id, slot, 'requesting', evidence, request_record,
                             response_record, timestamp_ms=timestamp_ms)
                self.model_request_started()
                completion = self.complete(evidence, request_record)
                raw_decision = completion['decision']
                response_record = completion.get('response', raw_decision)
                request_record['client_request'] = completion.get('request', {})
                self.persist(decision_id, slot, 'response_received', evidence,
                             request_record, response_record, raw_decision=raw_decision,
                             timestamp_ms=timestamp_ms)
            decision = self.validate(raw_decision, evidence)
        except Exception as exc:
            if isinstance(exc, DecisionPreparationError):
                evidence = exc.evidence
            diagnostic = getattr(exc, 'response_diagnostic', None)
            if isinstance(diagnostic, dict):
                # 只把脱敏回执带入持久化边界；异常原文不会进入数据库或通知。
                response_record = {
                    **response_record, 'malformed_response_diagnostic': diagnostic}
            if on_error is not None:
                on_error(exc)
            return self.fail(decision_id, slot, evidence, request_record,
                             response_record, raw_decision, exc, timestamp_ms)

        self.persist(decision_id, slot, 'validated', evidence, request_record,
                     response_record, raw_decision=raw_decision, decision=decision,
                     timestamp_ms=timestamp_ms)
        if defer_execution:
            return self.result(decision_id)
        return self.execute(decision_id, slot, decision, timestamp_ms)
