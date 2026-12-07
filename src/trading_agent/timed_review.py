"""弹性定时复核：一次性触发、常规预算、可过期的连续五分钟窗口。"""
from __future__ import annotations

import hashlib
import json
import threading
from decimal import Decimal, InvalidOperation

DAY_MS = 86_400_000


class TimedReviewTriggerError(ValueError):
    pass


class TimedReviewPolicyError(TimedReviewTriggerError):
    def __init__(self, reason: str, next_allowed_ms: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.next_allowed_ms = next_allowed_ms


def _integer(value, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f'{field} 必须是整数')
    try:
        output = int(str(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f'{field} 必须是整数') from exc
    if not minimum <= output <= maximum:
        raise ValueError(f'{field} 必须在 {minimum}～{maximum} 之间')
    return output


def normalize_timed_review_trigger(value) -> dict:
    if not isinstance(value, dict):
        raise TimedReviewTriggerError('timed_review_trigger 必须是对象')
    delay = _integer(value.get('review_after_seconds'),
                     'review_after_seconds', 300, 86400)
    urgency = value.get('urgency', 'normal')
    if urgency not in {'normal', 'burst'}:
        raise TimedReviewTriggerError('timed_review_trigger.urgency 仅允许 normal/burst')
    output = {'review_after_seconds': delay, 'urgency': urgency}
    for key in ('review_logic', 'invalidation'):
        text = value.get(key)
        if not isinstance(text, str) or not text.strip():
            raise TimedReviewTriggerError(f'timed_review_trigger.{key} 必须是非空字符串')
        output[key] = text.strip()[:1000]
    return output


def new_timed_review_trigger_id(decision_id: str) -> str:
    return 'trt-' + hashlib.sha256(decision_id.encode('utf-8')).hexdigest()[:16]


def burst_eligibility(evidence: dict, config: dict, *,
                      actual_position_present: bool) -> dict:
    """高频资格只认本地可核验证据，不接受模型自我声明。"""
    reasons = []
    if actual_position_present:
        reasons.append('actual_position_present')
    if (evidence.get('entry_workflows') or {}).get('active') is not None:
        reasons.append('active_entry_workflow')
    position_review = evidence.get('position_review_triggers')
    if isinstance(position_review, dict) and position_review.get('active_slot') == 1 \
            and position_review.get('status') in {'armed', 'triggered'}:
        reasons.append('active_position_review')
    if evidence.get('macro_event_context') is not None:
        reasons.append('macro_event_window')
    try:
        change_threshold = Decimal(str(config.get('burst_15m_change_pct', '0.5')))
        bandwidth_threshold = Decimal(str(config.get('burst_boll_bandwidth_pct', '1.0')))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError('定时复核波动率门槛不可解析') from exc
    for symbol, item in (evidence.get('market', {}).get('symbols') or {}).items():
        analysis = (item.get('kline_analysis') or {}).get('15m') or {}
        try:
            change = abs(Decimal(str(analysis.get('last_completed_change_pct', '0'))))
            bandwidth = Decimal(str((analysis.get('boll20') or {}).get(
                'bandwidth_pct', '0')))
        except (InvalidOperation, ValueError):
            continue
        if change >= change_threshold:
            reasons.append(f'{symbol}_15m_change_threshold')
        if bandwidth >= bandwidth_threshold:
            reasons.append(f'{symbol}_boll_bandwidth_threshold')
    return {'eligible': bool(reasons), 'reasons': sorted(set(reasons)),
            'change_threshold_pct': format(change_threshold, 'f'),
            'bandwidth_threshold_pct': format(bandwidth_threshold, 'f')}


class TimedReviewTriggerStore:
    def __init__(self, conn, config: dict | None = None):
        self.conn = conn
        config = config or {}
        self.normal_cooldown_ms = _integer(config.get('normal_cooldown_seconds', 1800),
            'timed_review_trigger.normal_cooldown_seconds', 300, 86400) * 1000
        self.normal_limit = _integer(config.get('normal_rolling_24h_limit', 6),
            'timed_review_trigger.normal_rolling_24h_limit', 1, 100)
        self.burst_max_reviews = _integer(config.get('burst_max_reviews', 3),
            'timed_review_trigger.burst_max_reviews', 2, 12)
        self.burst_window_ms = _integer(config.get('burst_window_seconds', 3600),
            'timed_review_trigger.burst_window_seconds', 300, 86400) * 1000
        self.burst_window_limit = _integer(config.get('burst_windows_24h_limit', 2),
            'timed_review_trigger.burst_windows_24h_limit', 1, 20)
        self.hard_limit = _integer(config.get('hard_rolling_24h_limit', 24),
            'timed_review_trigger.hard_rolling_24h_limit', 1, 500)
        self._lock = threading.RLock()
        self._migrate()

    def _migrate(self) -> None:
        with self.conn:
            self.conn.executescript('''
            CREATE TABLE IF NOT EXISTS timed_review_triggers(
              trigger_id TEXT PRIMARY KEY, revision INTEGER NOT NULL DEFAULT 1,
              review_after_seconds INTEGER NOT NULL, urgency TEXT NOT NULL,
              review_logic TEXT NOT NULL, invalidation TEXT NOT NULL,
              status TEXT NOT NULL, active_slot INTEGER NOT NULL DEFAULT 1,
              source_decision_id TEXT NOT NULL, parent_trigger_id TEXT,
              burst_id TEXT, burst_sequence INTEGER NOT NULL DEFAULT 0,
              policy_json TEXT NOT NULL, triggered_decision_id TEXT,
              created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL,
              due_ms INTEGER NOT NULL, triggered_ms INTEGER,
              resolved_ms INTEGER, resolution TEXT);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_one_active_timed_review
              ON timed_review_triggers(active_slot) WHERE active_slot=1;
            CREATE INDEX IF NOT EXISTS idx_timed_review_due
              ON timed_review_triggers(status,due_ms);
            CREATE TABLE IF NOT EXISTS timed_review_trigger_events(
              event_id INTEGER PRIMARY KEY AUTOINCREMENT, trigger_id TEXT NOT NULL,
              kind TEXT NOT NULL, payload_json TEXT NOT NULL, created_ms INTEGER NOT NULL);
            ''')

    @staticmethod
    def _dict(row) -> dict | None:
        return dict(row) if row is not None else None

    def get(self, trigger_id: str) -> dict | None:
        with self._lock:
            return self._dict(self.conn.execute(
                'SELECT * FROM timed_review_triggers WHERE trigger_id=?',
                (trigger_id,)).fetchone())

    def active(self) -> dict | None:
        with self._lock:
            return self._dict(self.conn.execute(
                'SELECT * FROM timed_review_triggers WHERE active_slot=1').fetchone())

    def _event(self, trigger_id: str, kind: str, timestamp_ms: int,
               payload: dict | None = None) -> None:
        self.conn.execute(
            '''INSERT INTO timed_review_trigger_events(
                 trigger_id,kind,payload_json,created_ms) VALUES (?,?,?,?)''',
            (trigger_id, kind, json.dumps(payload or {}, ensure_ascii=False, default=str),
             int(timestamp_ms)))

    def budget(self, timestamp_ms: int) -> dict:
        timestamp_ms = int(timestamp_ms)
        since = timestamp_ms - DAY_MS
        rows = list(self.conn.execute(
            '''SELECT urgency,burst_id,triggered_ms FROM timed_review_triggers
               WHERE triggered_ms IS NOT NULL AND triggered_ms>=? ORDER BY triggered_ms''',
            (since,)))
        normal = [row for row in rows if row['urgency'] == 'normal']
        bursts = sorted({row['burst_id'] for row in rows
                         if row['urgency'] == 'burst' and row['burst_id']})
        next_normal = None
        if rows:
            # 突发复核后也受常规冷却约束，禁止改称 normal 立即续期。
            next_normal = int(rows[-1]['triggered_ms']) + self.normal_cooldown_ms
        if len(normal) >= self.normal_limit:
            next_normal = max(next_normal or 0, int(normal[0]['triggered_ms']) + DAY_MS)
        next_hard = int(rows[0]['triggered_ms']) + DAY_MS if len(rows) >= self.hard_limit else None
        return {
            'rolling_24h_used': len(rows), 'rolling_24h_hard_limit': self.hard_limit,
            'normal_used': len(normal), 'normal_limit': self.normal_limit,
            'normal_cooldown_ms': self.normal_cooldown_ms,
            'normal_next_allowed_ms': next_normal,
            'burst_windows_used': len(bursts), 'burst_window_limit': self.burst_window_limit,
            'burst_max_reviews': self.burst_max_reviews,
            'next_hard_allowed_ms': next_hard,
        }

    def status(self, timestamp_ms: int) -> dict:
        with self._lock:
            return {'enabled': True, 'active': self.active(),
                    'budget': self.budget(timestamp_ms)}

    def arm(self, plan: dict, source_decision_id: str, timestamp_ms: int, *,
            eligibility: dict, timed_review: dict | None = None) -> dict:
        timestamp_ms = int(timestamp_ms)
        trigger_id = new_timed_review_trigger_id(source_decision_id)
        with self._lock, self.conn:
            previous = self.conn.execute(
                'SELECT * FROM timed_review_triggers WHERE active_slot=1').fetchone()
            if previous is not None and previous['trigger_id'] == trigger_id \
                    and previous['source_decision_id'] == source_decision_id:
                return self._dict(previous)
            if previous is not None:
                allowed_rearm = timed_review is not None \
                    and previous['trigger_id'] == timed_review.get('trigger_id') \
                    and previous['status'] == 'triggered'
                if not allowed_rearm:
                    raise TimedReviewPolicyError('timed_review_active_requires_keep_or_cancel')
            budget = self.budget(timestamp_ms)
            if budget['next_hard_allowed_ms'] is not None \
                    and timestamp_ms < budget['next_hard_allowed_ms']:
                raise TimedReviewPolicyError(
                    'timed_review_hard_budget_exhausted', budget['next_hard_allowed_ms'])
            urgency = plan['urgency']
            burst_id = None
            sequence = 0
            if previous is not None and previous['urgency'] == 'burst' \
                    and int(previous['burst_sequence']) >= self.burst_max_reviews \
                    and timestamp_ms - int(previous['triggered_ms']) <= self.burst_window_ms:
                raise TimedReviewPolicyError(
                    'timed_review_burst_cooldown',
                    int(previous['triggered_ms']) + self.burst_window_ms)
            if urgency == 'burst':
                if not eligibility.get('eligible'):
                    raise TimedReviewPolicyError(
                        'timed_review_burst_not_eligible', budget['normal_next_allowed_ms'])
                continuing = previous is not None and previous['urgency'] == 'burst' \
                    and previous['burst_id'] and int(previous['burst_sequence']) < self.burst_max_reviews \
                    and timestamp_ms - int(previous['triggered_ms']) <= self.burst_window_ms
                if continuing:
                    burst_id = previous['burst_id']
                    sequence = int(previous['burst_sequence']) + 1
                else:
                    if budget['burst_windows_used'] >= self.burst_window_limit:
                        row = self.conn.execute(
                            '''SELECT triggered_ms FROM timed_review_triggers
                               WHERE urgency='burst' AND burst_id IS NOT NULL AND triggered_ms>=?
                               ORDER BY triggered_ms LIMIT 1''',
                            (timestamp_ms - DAY_MS,)).fetchone()
                        next_allowed = int(row['triggered_ms']) + DAY_MS if row else None
                        raise TimedReviewPolicyError(
                            'timed_review_burst_window_budget_exhausted', next_allowed)
                    burst_id = 'trb-' + hashlib.sha256(
                        source_decision_id.encode('utf-8')).hexdigest()[:16]
                    sequence = 1
            else:
                next_allowed = budget['normal_next_allowed_ms']
                if next_allowed is not None and timestamp_ms < next_allowed:
                    raise TimedReviewPolicyError('timed_review_normal_cooldown', next_allowed)
            policy = {'eligibility': eligibility, 'budget_before_arm': budget,
                      'continuing_burst': bool(burst_id and previous
                          and previous['burst_id'] == burst_id)}
            if previous is not None:
                self.conn.execute(
                    '''UPDATE timed_review_triggers SET status='completed',active_slot=0,
                       resolved_ms=?,resolution='agent_rearmed',updated_ms=? WHERE trigger_id=?''',
                    (timestamp_ms, timestamp_ms, previous['trigger_id']))
                self._event(previous['trigger_id'], 'timed_review_rearmed', timestamp_ms,
                            {'next_trigger_id': trigger_id})
            self.conn.execute(
                '''INSERT INTO timed_review_triggers(
                     trigger_id,review_after_seconds,urgency,review_logic,invalidation,
                     status,active_slot,source_decision_id,parent_trigger_id,burst_id,
                     burst_sequence,policy_json,created_ms,updated_ms,due_ms)
                   VALUES (?,?,?,?,?,'armed',1,?,?,?,?,?,?,?,?)''',
                (trigger_id, plan['review_after_seconds'], urgency, plan['review_logic'],
                 plan['invalidation'], source_decision_id,
                 previous['trigger_id'] if previous is not None else None,
                 burst_id, sequence, json.dumps(policy, ensure_ascii=False, default=str),
                 timestamp_ms, timestamp_ms,
                 timestamp_ms + plan['review_after_seconds'] * 1000))
            current = self.get(trigger_id)
            self._event(trigger_id, 'timed_review_armed', timestamp_ms, {'trigger': current})
            return current

    def cancel(self, reason: str, timestamp_ms: int,
               expected_status: str | None = None) -> dict | None:
        with self._lock, self.conn:
            row = self.conn.execute(
                'SELECT * FROM timed_review_triggers WHERE active_slot=1').fetchone()
            if row is None or expected_status and row['status'] != expected_status:
                return None
            self.conn.execute(
                '''UPDATE timed_review_triggers SET status='cancelled',active_slot=0,
                   resolved_ms=?,resolution=?,updated_ms=? WHERE trigger_id=?''',
                (int(timestamp_ms), reason[:500], int(timestamp_ms), row['trigger_id']))
            self._event(row['trigger_id'], 'timed_review_cancelled', int(timestamp_ms),
                        {'reason': reason[:500]})
            return self.get(row['trigger_id'])

    def resolve(self, trigger_id: str, resolution: str, timestamp_ms: int) -> dict:
        with self._lock, self.conn:
            row = self.conn.execute(
                '''SELECT * FROM timed_review_triggers
                   WHERE trigger_id=? AND status='triggered' ''', (trigger_id,)).fetchone()
            if row is None:
                raise TimedReviewTriggerError('只有本次已触发定时复核可以结案')
            self.conn.execute(
                '''UPDATE timed_review_triggers SET status='completed',active_slot=0,
                   resolved_ms=?,resolution=?,updated_ms=? WHERE trigger_id=?''',
                (int(timestamp_ms), resolution[:500], int(timestamp_ms), trigger_id))
            self._event(trigger_id, 'timed_review_resolved', int(timestamp_ms),
                        {'resolution': resolution[:500]})
            return self.get(trigger_id)

    def mark_due(self, timestamp_ms: int) -> dict | None:
        with self._lock, self.conn:
            row = self.conn.execute(
                '''SELECT * FROM timed_review_triggers
                   WHERE active_slot=1 AND status='armed' AND due_ms<=?''',
                (int(timestamp_ms),)).fetchone()
            if row is None:
                return None
            decision_id = f"autonomous-timed-review-{row['trigger_id']}-{int(timestamp_ms)}"
            cursor = self.conn.execute(
                '''UPDATE timed_review_triggers SET status='triggered',triggered_ms=?,
                   triggered_decision_id=?,updated_ms=? WHERE trigger_id=? AND status='armed' ''',
                (int(timestamp_ms), decision_id, int(timestamp_ms), row['trigger_id']))
            if cursor.rowcount != 1:
                return None
            self._event(row['trigger_id'], 'timed_review_due', int(timestamp_ms),
                        {'decision_id': decision_id})
            return self.get(row['trigger_id'])
