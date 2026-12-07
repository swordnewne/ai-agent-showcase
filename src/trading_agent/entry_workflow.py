"""可恢复的分批入场工作流。

到价、Agent 复核、委托接受和真实成交是四个不同事实。本模块只负责持久化
状态机；模型、行情、账户风控和订单执行均通过端口注入，核心不直接访问网络。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Protocol

D = Decimal
ACTIVE = ('armed', 'review_pending', 'reviewing', 'waiting_fill')
TERMINAL_ORDERS = {'filled', 'expired', 'cancelled', 'rejected'}
REARM_COOLDOWN_MS = 15 * 60 * 1000
CHASE_GUARD_MS = 6 * 60 * 60 * 1000
ARM_GUARD_REASONS = {
    'entry_workflow_active_requires_keep_or_cancel',
    'entry_workflow_rearm_cooldown',
    'failed_rebound_structure_stale',
}


class EntryWorkflowError(ValueError):
    pass


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), default=str)


def _positive(value, field: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise EntryWorkflowError(f'{field} 必须是有限正数')
    try:
        number = D(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise EntryWorkflowError(f'{field} 不可解析') from exc
    if not number.is_finite() or number <= 0:
        raise EntryWorkflowError(f'{field} 必须是有限正数')
    return number


def _text(value, field: str, limit: int = 1000) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EntryWorkflowError(f'{field} 必须是非空字符串')
    return value.strip()[:limit]


@dataclass(frozen=True)
class RiskEnvelope:
    """整个计划共享的上限；批次只能消耗剩余额度，不能重置预算。"""

    max_total_margin: Decimal
    max_total_risk_fraction: Decimal
    batch_margin_weights: tuple[Decimal, ...]

    @classmethod
    def parse(cls, value: dict, batches: int) -> 'RiskEnvelope':
        if not isinstance(value, dict):
            raise EntryWorkflowError('entry_workflow.risk 必须是对象')
        margin = _positive(value.get('max_total_margin'), 'risk.max_total_margin')
        fraction = _positive(value.get('max_total_risk_fraction'),
                             'risk.max_total_risk_fraction')
        if fraction > 1:
            raise EntryWorkflowError('risk.max_total_risk_fraction 不得大于 1')
        raw_weights = value.get('batch_margin_weights')
        if raw_weights is None:
            weights = tuple(D('1') / D(batches) for _ in range(batches))
        else:
            if not isinstance(raw_weights, list) or len(raw_weights) != batches:
                raise EntryWorkflowError('risk.batch_margin_weights 数量必须与批次数一致')
            weights = tuple(_positive(item, 'risk.batch_margin_weights') for item in raw_weights)
        if sum(weights, D('0')) > 1:
            raise EntryWorkflowError('分批保证金权重之和不得大于 1')
        return cls(margin, fraction, weights)

    def to_dict(self) -> dict:
        return {'max_total_margin': format(self.max_total_margin, 'f'),
                'max_total_risk_fraction': format(self.max_total_risk_fraction, 'f'),
                'batch_margin_weights': [format(item, 'f') for item in self.batch_margin_weights]}


@dataclass(frozen=True)
class EntryPlan:
    symbol: str
    position_side: str
    mode: str
    zone_low: Decimal
    zone_high: Decimal
    ttl_seconds: int
    entry_logic: str
    invalidation: str
    batches: int
    risk: RiskEnvelope
    trigger_price: Decimal | None = None
    condition: str | None = None
    require_closed_candle: bool = False
    rejection_price: Decimal | None = None

    @classmethod
    def parse(cls, value: dict, symbols) -> 'EntryPlan':
        if not isinstance(value, dict):
            raise EntryWorkflowError('entry_workflow 必须是对象')
        symbol = value.get('symbol')
        side = value.get('position_side')
        if symbol not in symbols or side not in {'LONG', 'SHORT'}:
            raise EntryWorkflowError('入场工作流 symbol/position_side 不在白名单内')
        mode = value.get('mode')
        if mode not in {'direct_limit', 'zone_wait', 'candle_close', 'breakout_follow',
                        'failed_rebound'}:
            raise EntryWorkflowError('未知入场工作流 mode')
        low = _positive(value.get('zone_low'), 'zone_low')
        high = _positive(value.get('zone_high'), 'zone_high')
        if low > high:
            raise EntryWorkflowError('zone_low 不得高于 zone_high')
        if isinstance(value.get('ttl_seconds'), bool):
            raise EntryWorkflowError('ttl_seconds 必须是整数')
        try:
            ttl = int(value.get('ttl_seconds'))
        except (TypeError, ValueError) as exc:
            raise EntryWorkflowError('ttl_seconds 必须是整数') from exc
        if not 60 <= ttl <= 86400:
            raise EntryWorkflowError('ttl_seconds 必须在 60～86400 秒之间')
        batches = value.get('batches', 1)
        if isinstance(batches, bool) or batches not in {1, 2}:
            raise EntryWorkflowError('入场工作流仅允许一批或两批')
        trigger = condition = rejection = None
        if mode in {'breakout_follow', 'failed_rebound'}:
            trigger = _positive(value.get('trigger_price'), 'trigger_price')
            condition = value.get('condition')
            if condition not in {'above', 'below'}:
                raise EntryWorkflowError('突破或失败反抽必须提供 above/below condition')
        if mode == 'failed_rebound':
            rejection = _positive(value.get('rejection_price'), 'rejection_price')
            expected = 'below' if side == 'SHORT' else 'above'
            if condition != expected:
                raise EntryWorkflowError('失败反抽的破位方向必须与开仓方向一致')
            valid_structure = trigger < rejection < low if side == 'SHORT' \
                else high < rejection < trigger
            if not valid_structure:
                raise EntryWorkflowError(
                    '失败反抽必须满足 SHORT: trigger<rejection<zone_low；'
                    'LONG: zone_high<rejection<trigger')
        require_close = value.get(
            'require_closed_candle', mode in {'candle_close', 'failed_rebound'})
        if not isinstance(require_close, bool):
            raise EntryWorkflowError('require_closed_candle 必须是布尔值')
        if mode in {'candle_close', 'failed_rebound'} and not require_close:
            raise EntryWorkflowError('收盘确认模式不得关闭 require_closed_candle')
        return cls(symbol, side, mode, low, high, ttl,
                   _text(value.get('entry_logic'), 'entry_logic'),
                   _text(value.get('invalidation'), 'invalidation'), batches,
                   RiskEnvelope.parse(value.get('risk'), batches), trigger, condition,
                   require_close, rejection)

    def to_dict(self) -> dict:
        return {
            'symbol': self.symbol, 'position_side': self.position_side, 'mode': self.mode,
            'zone_low': format(self.zone_low, 'f'), 'zone_high': format(self.zone_high, 'f'),
            'ttl_seconds': self.ttl_seconds, 'entry_logic': self.entry_logic,
            'invalidation': self.invalidation, 'batches': self.batches,
            'risk': self.risk.to_dict(),
            'trigger_price': format(self.trigger_price, 'f') if self.trigger_price else None,
            'condition': self.condition, 'require_closed_candle': self.require_closed_candle,
            'rejection_price': (
                format(self.rejection_price, 'f') if self.rejection_price else None),
        }


@dataclass(frozen=True)
class ReviewOutbox:
    review_id: str
    plan_id: str
    batch: int
    decision_id: str
    execution_fingerprint: str
    status: str


class DecisionPort(Protocol):
    def review(self, review: dict, plan: dict) -> dict: ...


class MarketDataPort(Protocol):
    def quote(self, symbol: str): ...


class EntryExecutionPort(Protocol):
    def submit(self, review: dict, decision: dict) -> dict: ...
    def order_state(self, fingerprint: str) -> dict: ...


class AccountGuard(Protocol):
    def review(self, plan: dict, review: dict, decision: dict) -> dict: ...


class WorkflowStore(Protocol):
    def active(self) -> dict | None: ...
    def get_review(self, review_id: str) -> dict | None: ...


class SQLiteWorkflowStore:
    def __init__(self, conn):
        self.conn = conn
        self._migrate()

    def _migrate(self) -> None:
        with self.conn:
            self.conn.executescript('''
            CREATE TABLE IF NOT EXISTS entry_workflow_plans(
              plan_id TEXT PRIMARY KEY, revision INTEGER NOT NULL DEFAULT 1,
              symbol TEXT NOT NULL, position_side TEXT NOT NULL,
              status TEXT NOT NULL, active_slot INTEGER NOT NULL DEFAULT 1,
              spec_json TEXT NOT NULL, risk_json TEXT NOT NULL,
              source_decision_id TEXT NOT NULL, current_batch INTEGER NOT NULL DEFAULT 1,
              spent_margin TEXT NOT NULL DEFAULT '0', created_ms INTEGER NOT NULL,
              updated_ms INTEGER NOT NULL, expire_ms INTEGER NOT NULL,
              review_not_before_ms INTEGER NOT NULL DEFAULT 0,
              resolved_ms INTEGER, resolution TEXT);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_one_active_entry_workflow
              ON entry_workflow_plans(active_slot) WHERE active_slot=1;
            CREATE TABLE IF NOT EXISTS entry_workflow_reviews(
              review_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, batch INTEGER NOT NULL,
              sequence INTEGER NOT NULL, decision_id TEXT NOT NULL UNIQUE,
              execution_fingerprint TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
              lease_owner TEXT, lease_until_ms INTEGER, attempts INTEGER NOT NULL DEFAULT 0,
              trigger_json TEXT NOT NULL, decision_json TEXT, execution_json TEXT,
              error TEXT, created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL,
              completed_ms INTEGER);
            CREATE INDEX IF NOT EXISTS idx_entry_workflow_review_queue
              ON entry_workflow_reviews(status,lease_until_ms,created_ms);
            CREATE TABLE IF NOT EXISTS entry_workflow_events(
              event_id INTEGER PRIMARY KEY AUTOINCREMENT, plan_id TEXT NOT NULL,
              review_id TEXT, kind TEXT NOT NULL, payload_json TEXT NOT NULL,
              created_ms INTEGER NOT NULL);
            ''')
            columns = {row['name'] for row in self.conn.execute(
                'PRAGMA table_info(entry_workflow_plans)')}
            if 'review_not_before_ms' not in columns:
                self.conn.execute(
                    '''ALTER TABLE entry_workflow_plans
                       ADD COLUMN review_not_before_ms INTEGER NOT NULL DEFAULT 0''')

    @staticmethod
    def _dict(row) -> dict | None:
        return dict(row) if row is not None else None

    def active(self) -> dict | None:
        return self._dict(self.conn.execute(
            'SELECT * FROM entry_workflow_plans WHERE active_slot=1').fetchone())

    def get_plan(self, plan_id: str) -> dict | None:
        return self._dict(self.conn.execute(
            'SELECT * FROM entry_workflow_plans WHERE plan_id=?', (plan_id,)).fetchone())

    def get_review(self, review_id: str) -> dict | None:
        return self._dict(self.conn.execute(
            'SELECT * FROM entry_workflow_reviews WHERE review_id=?', (review_id,)).fetchone())

    def event(self, plan_id: str, review_id: str | None, kind: str,
              payload: dict, timestamp_ms: int) -> None:
        self.conn.execute(
            '''INSERT INTO entry_workflow_events(plan_id,review_id,kind,payload_json,created_ms)
               VALUES (?,?,?,?,?)''',
            (plan_id, review_id, kind, _canonical(payload), int(timestamp_ms)))


class EntryWorkflow:
    """一个活动计划、每批一次独立复核；SQLite 是恢复与去重事实源。"""

    def __init__(self, conn, *, decision: DecisionPort, market: MarketDataPort,
                 execution: EntryExecutionPort, account_guard: AccountGuard,
                 lease_seconds: int = 300):
        if lease_seconds < 30:
            raise ValueError('工作流租约不得短于 30 秒')
        self.conn = conn
        self.store = SQLiteWorkflowStore(conn)
        self.decision = decision
        self.market = market
        self.execution = execution
        self.account_guard = account_guard
        self.lease_seconds = int(lease_seconds)
        self._lock = threading.RLock()

    @staticmethod
    def _plan_id(source_decision_id: str) -> str:
        return 'ew-' + hashlib.sha256(source_decision_id.encode()).hexdigest()[:20]

    @staticmethod
    def _reference_price(plan: EntryPlan) -> Decimal:
        if plan.mode in {'breakout_follow', 'failed_rebound'}:
            return plan.trigger_price
        return (plan.zone_low + plan.zone_high) / D('2')

    def _guard_rearm(self, plan: EntryPlan, timestamp_ms: int) -> dict | None:
        """保留重设节奏保护；价格方向变化只形成证据，不代替 Agent 否决交易。"""
        previous = self.conn.execute(
            '''SELECT * FROM entry_workflow_plans
               WHERE active_slot=0 AND status='cancelled'
                 AND resolution LIKE 'agent_cancel:%'
               ORDER BY resolved_ms DESC,plan_id DESC LIMIT 1''').fetchone()
        if previous is None:
            return None
        elapsed = int(timestamp_ms) - int(previous['resolved_ms'])
        if elapsed < REARM_COOLDOWN_MS:
            raise EntryWorkflowError('entry_workflow_rearm_cooldown')
        if elapsed > CHASE_GUARD_MS:
            return None
        old = EntryPlan.parse(json.loads(previous['spec_json']), (previous['symbol'],))
        if (plan.symbol, plan.position_side, plan.mode) != (
                old.symbol, old.position_side, old.mode):
            return None
        old_price, new_price = self._reference_price(old), self._reference_price(plan)
        chasing = (plan.position_side == 'SHORT' and new_price < old_price) or (
            plan.position_side == 'LONG' and new_price > old_price)
        if not chasing:
            return None
        return {
            'kind': 'entry_workflow_chase_risk',
            'detected': True,
            'enforcement': 'advisory_only',
            'symbol': plan.symbol,
            'position_side': plan.position_side,
            'mode': plan.mode,
            'previous_plan_id': previous['plan_id'],
            'previous_cancelled_ms': int(previous['resolved_ms']),
            'elapsed_since_cancel_ms': elapsed,
            'previous_reference_price': format(old_price, 'f'),
            'new_reference_price': format(new_price, 'f'),
            'interpretation': '同标的、同方向、同模式的参考价向历史不利方向移动；'
                              '可能属于追价，也可能来自新结构，由 Agent 按最新证据判断。',
        }

    def _failed_rebound_quote(self, plan: EntryPlan) -> dict:
        """在网络阶段冻结结构证据，不把行情请求带入 SQLite 写事务。"""
        quote = self.market.quote(plan.symbol)
        executable = _positive(
            quote.ask if plan.position_side == 'LONG' else quote.bid,
            'failed_rebound_executable')
        valid_market = plan.trigger_price < executable < plan.rejection_price \
            if plan.position_side == 'SHORT' \
            else plan.rejection_price < executable < plan.trigger_price
        if not valid_market:
            # 已破位属于补追，已越过反抽极值属于结构过期；两者都不得新布置。
            raise EntryWorkflowError('failed_rebound_structure_stale')
        return {
            'bid': format(D(str(quote.bid)), 'f'),
            'ask': format(D(str(quote.ask)), 'f'),
            'executable_price': format(executable, 'f'),
        }

    def arm(self, command: dict) -> dict:
        plan = EntryPlan.parse(command.get('entry_workflow'), command['symbols'])
        source_id = str(command['source_decision_id'])
        timestamp_ms = int(command['timestamp_ms'])
        plan_id = self._plan_id(source_id)
        structure_quote = self._failed_rebound_quote(plan) \
            if plan.mode == 'failed_rebound' else None
        with self._lock, self.conn:
            previous = self.store.active()
            if previous is not None:
                if previous['plan_id'] == plan_id:
                    return self.status()
                raise EntryWorkflowError('entry_workflow_active_requires_keep_or_cancel')
            rearm_advisory = self._guard_rearm(plan, timestamp_ms)
            self.conn.execute(
                '''INSERT INTO entry_workflow_plans(
                     plan_id,symbol,position_side,status,spec_json,risk_json,
                     source_decision_id,created_ms,updated_ms,expire_ms)
                   VALUES (?,?,?,'armed',?,?,?,?,?,?)''',
                (plan_id, plan.symbol, plan.position_side, _canonical(plan.to_dict()),
                 _canonical(plan.risk.to_dict()), source_id, timestamp_ms, timestamp_ms,
                 timestamp_ms + plan.ttl_seconds * 1000))
            self.store.event(plan_id, None, 'entry_workflow_armed', {
                'plan': plan.to_dict(), 'risk': plan.risk.to_dict(),
                'batch_fallback': command.get('batch_fallback'),
                'structure_quote': structure_quote,
                'rearm_advisory': rearm_advisory}, timestamp_ms)
            if plan.mode == 'direct_limit':
                self._enqueue(self.store.get_plan(plan_id), {
                    'bid': format(plan.zone_low, 'f'), 'ask': format(plan.zone_high, 'f'),
                    'observed_ms': timestamp_ms, 'reason': 'direct_limit_armed'}, timestamp_ms)
            return {**self.status(), 'rearm_advisory': rearm_advisory}

    def _finish(self, plan: dict, status: str, reason: str, timestamp_ms: int) -> None:
        self.conn.execute(
            '''UPDATE entry_workflow_plans SET status=?,active_slot=0,resolution=?,
               resolved_ms=?,updated_ms=? WHERE plan_id=? AND active_slot=1''',
            (status, reason[:500], int(timestamp_ms), int(timestamp_ms), plan['plan_id']))
        self.store.event(plan['plan_id'], None, 'entry_workflow_' + status,
                         {'reason': reason[:500]}, timestamp_ms)

    def cancel(self, reason: str, timestamp_ms: int) -> dict:
        """显式取消未下单计划；等待成交的订单必须先由执行器终结并对账。"""
        with self._lock, self.conn:
            row = self.store.active()
            if row is None:
                return {'cancelled': False, 'reason': 'no_active_workflow'}
            if row['status'] == 'waiting_fill':
                raise EntryWorkflowError('工作流已有入场委托，禁止脱离订单对账直接取消')
            self._finish(row, 'cancelled', _text(reason, 'reason', 500), int(timestamp_ms))
            return {'cancelled': True, 'plan_id': row['plan_id']}

    def _matches(self, plan: EntryPlan, quote, *, armed_ms: int = 0) -> bool:
        executable = D(str(quote.ask if plan.position_side == 'LONG' else quote.bid))
        confirmation = executable
        if plan.require_closed_candle:
            if not bool(getattr(quote, 'closed_candle', False)):
                return False
            try:
                confirmation = _positive(
                    getattr(quote, 'closed_candle_price', None), 'closed_candle_price')
            except EntryWorkflowError:
                return False
            if plan.mode == 'failed_rebound':
                close_time = getattr(quote, 'closed_candle_close_time', None)
                if close_time is None or int(close_time) < int(armed_ms):
                    # 旧收盘信号不能替代布置后的新结构确认。
                    return False
        in_zone = plan.zone_low <= confirmation <= plan.zone_high
        if plan.mode in {'zone_wait', 'candle_close'} and not in_zone:
            return False
        if plan.mode in {'breakout_follow', 'failed_rebound'}:
            crossed = confirmation >= plan.trigger_price if plan.condition == 'above' \
                else confirmation <= plan.trigger_price
            if not crossed:
                return False
        return True

    def _enqueue(self, row: dict, quote: dict, timestamp_ms: int) -> dict | None:
        batch = int(row['current_batch'])
        # 每一批至多一个复核；decision_id/fingerprint 在到价事务内固定。
        identity = f"{row['plan_id']}:{batch}:{row['revision']}"
        review_id = 'ewr-' + hashlib.sha256(identity.encode()).hexdigest()[:20]
        decision_id = 'autonomous-entry-workflow-' + review_id
        cursor = self.conn.execute(
            '''UPDATE entry_workflow_plans SET status='review_pending',updated_ms=?
               WHERE plan_id=? AND status='armed' AND active_slot=1''',
            (int(timestamp_ms), row['plan_id']))
        if cursor.rowcount != 1:
            return None
        self.conn.execute(
            '''INSERT INTO entry_workflow_reviews(
                 review_id,plan_id,batch,sequence,decision_id,execution_fingerprint,
                 status,trigger_json,created_ms,updated_ms)
               VALUES (?,?,?,?,?,?,'pending',?,?,?)''',
            (review_id, row['plan_id'], batch, row['revision'], decision_id,
             f'autonomous:{decision_id}', _canonical(quote), int(timestamp_ms), int(timestamp_ms)))
        self.store.event(row['plan_id'], review_id, 'entry_workflow_price_reached',
                         {'quote': quote, 'batch': batch}, timestamp_ms)
        return self.store.get_review(review_id)

    def on_quote(self, quote, timestamp_ms: int | None = None) -> dict | None:
        """只做到价与 outbox 落库；绝不在行情线程调用模型或订单接口。"""
        observed = int(timestamp_ms or getattr(quote, 'observed_ms', 0)
                       or time.time() * 1000)
        with self._lock, self.conn:
            row = self.store.active()
            if row is None:
                return None
            if int(row['expire_ms']) <= observed and row['status'] == 'armed':
                self._finish(row, 'expired', 'ttl_expired_without_chase', observed)
                return None
            if row['status'] != 'armed' or row['symbol'] != str(quote.symbol).upper():
                return None
            plan = EntryPlan.parse(json.loads(row['spec_json']), (row['symbol'],))
            if plan.mode == 'failed_rebound':
                executable = D(str(
                    quote.ask if plan.position_side == 'LONG' else quote.bid))
                invalidated = executable >= plan.rejection_price \
                    if plan.position_side == 'SHORT' else executable <= plan.rejection_price
                if invalidated:
                    self._finish(row, 'cancelled',
                                 'structure_invalidated: failed_rebound_extreme_crossed', observed)
                    return None
            if observed < int(row['review_not_before_ms']):
                return None
            if not self._matches(plan, quote, armed_ms=int(row['created_ms'])):
                return None
            payload = {'symbol': row['symbol'], 'bid': format(D(str(quote.bid)), 'f'),
                       'ask': format(D(str(quote.ask)), 'f'), 'observed_ms': observed,
                       'closed_candle': bool(getattr(quote, 'closed_candle', False)),
                       'closed_candle_price': (
                           format(D(str(getattr(quote, 'closed_candle_price'))), 'f')
                           if getattr(quote, 'closed_candle_price', None) is not None else None),
                       'closed_candle_close_time': getattr(
                           quote, 'closed_candle_close_time', None),
                       'batch': int(row['current_batch'])}
            return self._enqueue(row, payload, observed)

    def _advance_fill(self, timestamp_ms: int) -> None:
        rows = list(self.conn.execute(
            '''SELECT p.*,r.review_id,r.execution_fingerprint,r.batch
               FROM entry_workflow_plans p JOIN entry_workflow_reviews r
                 ON r.plan_id=p.plan_id AND r.batch=p.current_batch
               WHERE p.active_slot=1 AND p.status='waiting_fill' '''))
        for row in rows:
            state = self.execution.order_state(row['execution_fingerprint'])
            if str(state.get('status', 'pending')) not in TERMINAL_ORDERS:
                continue
            executed = D(str(state.get('executed_qty', '0')))
            plan = json.loads(row['spec_json'])
            self.store.event(row['plan_id'], row['review_id'], 'entry_workflow_order_terminal',
                             {'order': state, 'executed_qty': format(executed, 'f')}, timestamp_ms)
            if int(row['batch']) == 1 and int(plan['batches']) == 2 and executed > 0:
                self.conn.execute(
                    '''UPDATE entry_workflow_plans SET status='armed',current_batch=2,
                       revision=revision+1,updated_ms=? WHERE plan_id=?''',
                    (timestamp_ms, row['plan_id']))
                self.store.event(row['plan_id'], None, 'entry_workflow_second_batch_armed',
                                 {'first_order': state}, timestamp_ms)
            else:
                # 首批零成交、撤单或第二单终结都不能重新解释成新的入场额度。
                self._finish(row, 'completed', 'order_terminal_no_more_batches', timestamp_ms)

    def review_next(self, worker_id: str, timestamp_ms: int | None = None) -> dict | None:
        with self._lock:
            # 生产未显式传时取当前时间；显式 refresh 时刻则贯穿证据、租约和执行。
            now = int(timestamp_ms or time.time() * 1000)
            with self.conn:
                self._advance_fill(now)
                row = self.conn.execute(
                    '''SELECT r.* FROM entry_workflow_reviews r
                       JOIN entry_workflow_plans p ON p.plan_id=r.plan_id
                       WHERE p.active_slot=1 AND (r.status='pending' OR
                         (r.status='leased' AND r.lease_until_ms<?))
                       ORDER BY r.created_ms,r.review_id LIMIT 1''', (now,)).fetchone()
                if row is None:
                    return None
                claimed = self.conn.execute(
                    '''UPDATE entry_workflow_reviews SET status='leased',lease_owner=?,
                       lease_until_ms=?,attempts=attempts+1,updated_ms=?
                       WHERE review_id=? AND (status='pending' OR
                         (status='leased' AND lease_until_ms<?))''',
                    (worker_id, now + self.lease_seconds * 1000, now, row['review_id'], now))
                if claimed.rowcount != 1:
                    return None
                self.conn.execute(
                    "UPDATE entry_workflow_plans SET status='reviewing',updated_ms=? WHERE plan_id=?",
                    (now, row['plan_id']))
                review = self.store.get_review(row['review_id'])
                self.store.event(row['plan_id'], row['review_id'], 'entry_workflow_review_started',
                                 {'worker_id': worker_id, 'attempt': review['attempts']}, now)
            plan_row = self.store.get_plan(review['plan_id'])
            plan = json.loads(plan_row['spec_json'])
            try:
                review_context = {**review, 'review_started_ms': now}
                if review['decision_json']:
                    # 已写入订单只按原指纹对账；若确定尚未产生本地订单，重新校验
                    # 当前价格与风险，但不再次请求模型、不更换委托身份。
                    decision = json.loads(review['decision_json'])
                    if decision.get('action') in {'open', 'add'} \
                            and self.execution.order_state(
                                review['execution_fingerprint']).get('status') == 'missing':
                        decision = self.account_guard.review(plan, review_context, decision)
                else:
                    reviewed = self.decision.review(review_context, plan)
                    if reviewed.get('status') not in {'validated', 'completed'} \
                            or not isinstance(reviewed.get('decision'), dict):
                        raise EntryWorkflowError(
                            f"复核未产生有效决策：{reviewed.get('error') or reviewed.get('status')}")
                    decision = reviewed['decision']
                    if decision.get('action') in {'open', 'add'}:
                        expected = 'open' if int(review['batch']) == 1 else 'add'
                        if decision['action'] != expected \
                                or decision.get('symbol') != plan_row['symbol'] \
                                or decision.get('position_side') != plan_row['position_side']:
                            raise EntryWorkflowError('复核不得改变批次动作、标的或方向')
                        decision = self.account_guard.review(plan, review_context, decision)
                    elif decision.get('action') not in {'hold', 'cancel_workflow'}:
                        raise EntryWorkflowError(
                            '入场复核只允许 hold/cancel_workflow 或本批次 open/add')
                    with self.conn:
                        self.conn.execute(
                            '''UPDATE entry_workflow_reviews SET decision_json=?,updated_ms=?
                               WHERE review_id=?''',
                            (_canonical(decision), now, review['review_id']))
                        self.store.event(review['plan_id'], review['review_id'],
                                         'entry_workflow_review_validated',
                                         {'decision': decision}, now)
                current = self.store.get_plan(review['plan_id'])
                if current is None or not current['active_slot']:
                    raise EntryWorkflowError('工作流已取消或结案，禁止继续执行旧复核')
                if decision.get('action') == 'hold':
                    outcome = {'status': 'held', 'reason': 'agent_hold_rearmed'}
                elif decision.get('action') == 'cancel_workflow':
                    outcome = {'status': 'cancelled', 'reason': 'agent_cancel'}
                else:
                    try:
                        outcome = self.execution.submit(review, decision)
                    except Exception as exc:
                        # 委托结果未知不是“无订单”。保留已校验决策和稳定指纹，下轮对账恢复。
                        with self.conn:
                            self.conn.execute(
                                '''UPDATE entry_workflow_reviews SET status='pending',lease_owner=NULL,
                                   lease_until_ms=NULL,error=?,updated_ms=? WHERE review_id=?''',
                                (f'{type(exc).__name__}: {exc}'[:1000], now, review['review_id']))
                            self.conn.execute(
                                '''UPDATE entry_workflow_plans SET status='review_pending',updated_ms=?
                                   WHERE plan_id=?''', (now, review['plan_id']))
                            self.store.event(
                                review['plan_id'], review['review_id'], 'entry_workflow_execution_unknown',
                                {'error': f'{type(exc).__name__}: {exc}'[:1000],
                                 'execution_fingerprint': review['execution_fingerprint']}, now)
                        return {'review_id': review['review_id'],
                                'decision_id': review['decision_id'], 'status': 'recovery_pending',
                                'error': f'{type(exc).__name__}: {exc}'[:1000]}
                if outcome.get('status') == 'duplicate':
                    outcome = {**outcome, **self.execution.order_state(
                        review['execution_fingerprint'])}
                with self.conn:
                    self.conn.execute(
                        '''UPDATE entry_workflow_reviews SET status='completed',
                           execution_json=?,lease_owner=NULL,lease_until_ms=NULL,error=NULL,
                           completed_ms=?,updated_ms=? WHERE review_id=?''',
                        (_canonical(outcome), now, now, review['review_id']))
                    self.store.event(review['plan_id'], review['review_id'],
                                     'entry_workflow_review_completed',
                                     {'decision': decision, 'execution': outcome}, now)
                    current = self.store.get_plan(review['plan_id'])
                    if decision.get('action') == 'hold':
                        # 消费本次复核而非原计划；下一根 15m K 线前不在同一触发内反复请求。
                        next_review_ms = (now // 900000 + 1) * 900000
                        self.conn.execute(
                            '''UPDATE entry_workflow_plans SET status='armed',revision=revision+1,
                               review_not_before_ms=?,updated_ms=? WHERE plan_id=? AND active_slot=1''',
                            (next_review_ms, now, review['plan_id']))
                        self.store.event(
                            review['plan_id'], review['review_id'], 'entry_workflow_hold_rearmed',
                            {'review_not_before_ms': next_review_ms,
                             'expire_ms': int(current['expire_ms'])}, now)
                    elif decision.get('action') == 'cancel_workflow':
                        self._finish(current, 'cancelled',
                                     'agent_cancel: ' + str(decision.get('reason', '')), now)
                    elif outcome.get('order_id') or outcome.get('orders'):
                        reserved = D(str(outcome.get('margin', '0')))
                        if outcome.get('orders'):
                            reserved = sum((D(str(item.get('margin', '0')))
                                            for item in outcome['orders']), D('0'))
                        self.conn.execute(
                            '''UPDATE entry_workflow_plans SET status='waiting_fill',spent_margin=?,
                               updated_ms=? WHERE plan_id=?''',
                            (format(D(current['spent_margin']) + reserved, 'f'),
                             now, review['plan_id']))
                    else:
                        self._finish(current, 'completed', 'execution_rejected_or_skipped', now)
                return {'review_id': review['review_id'], 'decision_id': review['decision_id'],
                        'decision': decision, 'execution': outcome}
            except Exception as exc:
                with self.conn:
                    self.conn.execute(
                        '''UPDATE entry_workflow_reviews SET status='failed',error=?,
                           lease_owner=NULL,lease_until_ms=NULL,updated_ms=? WHERE review_id=?''',
                        (f'{type(exc).__name__}: {exc}'[:1000], int(time.time() * 1000),
                         review['review_id']))
                    current = self.store.get_plan(review['plan_id'])
                    if current is not None and current['active_slot']:
                        self._finish(current, 'failed', 'review_failed_closed', now)
                    self.store.event(review['plan_id'], review['review_id'],
                                     'entry_workflow_review_failed',
                                     {'error': f'{type(exc).__name__}: {exc}'[:1000]}, now)
                return {'review_id': review['review_id'], 'decision_id': review['decision_id'],
                        'status': 'failed', 'error': f'{type(exc).__name__}: {exc}'[:1000]}

    def recover(self, worker_id: str, timestamp_ms: int | None = None) -> dict:
        """启动恢复接管旧 worker 的租约；调用方须先取得本组单实例锁。"""
        with self._lock, self.conn:
            self.conn.execute(
                '''UPDATE entry_workflow_reviews SET status='pending',lease_owner=NULL,
                   lease_until_ms=NULL WHERE status='leased' AND lease_owner<>?''',
                (worker_id,))
        return self.review_next(worker_id, timestamp_ms) or {'status': 'idle'}

    def status(self) -> dict:
        with self._lock:
            plan = self.store.active()
            recent = list(self.conn.execute(
                '''SELECT * FROM entry_workflow_plans WHERE active_slot=0
                   ORDER BY resolved_ms DESC,plan_id DESC LIMIT 3'''))

            def view(row) -> dict:
                return {
                    'plan_id': row['plan_id'], 'symbol': row['symbol'],
                    'position_side': row['position_side'], 'status': row['status'],
                    'current_batch': row['current_batch'], 'created_ms': row['created_ms'],
                    'updated_ms': row['updated_ms'], 'expire_ms': row['expire_ms'],
                    'review_not_before_ms': row['review_not_before_ms'],
                    'resolved_ms': row['resolved_ms'], 'resolution': row['resolution'],
                    'source_decision_id': row['source_decision_id'],
                    'plan': json.loads(row['spec_json']),
                    'risk': json.loads(row['risk_json']),
                }

            active = view(plan) if plan is not None else None
            if active is not None:
                review = self.conn.execute(
                    '''SELECT review_id,batch,decision_id,execution_fingerprint,status,attempts,error
                       FROM entry_workflow_reviews WHERE plan_id=?
                       ORDER BY created_ms DESC LIMIT 1''', (plan['plan_id'],)).fetchone()
                active['latest_review'] = dict(review) if review else None
            return {'enabled': True, 'active': active,
                    'recent_resolved': [view(row) for row in recent]}
