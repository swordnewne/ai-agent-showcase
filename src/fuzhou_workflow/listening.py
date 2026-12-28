"""Route-independent listening tickets with idempotent receipt recovery.

Only local state is handled here: no audio upload, model request or platform call.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import sqlite3
import uuid


@dataclass(frozen=True)
class WorkItem:
    item_id: str
    package_id: str
    task_id: str
    row_ids: tuple[int, ...]
    audio_sha256: str

    def __post_init__(self) -> None:
        if not self.item_id or not self.package_id or not self.task_id:
            raise ValueError("work identity is required")
        if not self.row_ids or len(set(self.row_ids)) != len(self.row_ids):
            raise ValueError("row_ids must be non-empty and unique")
        if len(self.audio_sha256) != 64:
            raise ValueError("audio_sha256 must be a sha256 hex digest")


@dataclass(frozen=True)
class Receipt:
    ticket_id: str
    package_id: str
    task_id: str
    row_ids: tuple[int, ...]
    audio_sha256: str
    prompt_sha256: str
    payload: dict


@dataclass(frozen=True)
class Ticket:
    ticket_id: str
    item: WorkItem
    stage: str
    revision: int
    route: str
    prompt_sha256: str
    status: str
    created_ms: int
    updated_ms: int
    superseded_by: str | None
    note: str = ""


class ListeningLedger:
    """Share listening progress across direct and relay audio routes."""

    def __init__(self, db_path: str = ":memory:") -> None:
        self.db = sqlite3.connect(db_path)
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS tickets(
                ticket_id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                stage TEXT NOT NULL,
                revision INTEGER NOT NULL,
                route TEXT NOT NULL,
                package_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                row_ids TEXT NOT NULL,
                audio_sha256 TEXT NOT NULL,
                prompt_sha256 TEXT NOT NULL,
                status TEXT NOT NULL,
                created_ms INTEGER NOT NULL,
                updated_ms INTEGER NOT NULL,
                superseded_by TEXT,
                note TEXT NOT NULL DEFAULT '',
                receipt_json TEXT,
                UNIQUE(item_id, stage, revision)
            )"""
        )
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(tickets)")}
        if "note" not in columns:
            self.db.execute("ALTER TABLE tickets ADD COLUMN note TEXT NOT NULL DEFAULT ''")
        self.db.commit()

    @staticmethod
    def _validate_route(stage: str, route: str) -> None:
        if stage not in {"A", "C"} or route not in {"direct", "relay"}:
            raise ValueError("listening stage must be A/C and route direct/relay")

    def _row_ticket(self, row: sqlite3.Row) -> Ticket:
        item = WorkItem(
            row["item_id"], row["package_id"], row["task_id"],
            tuple(json.loads(row["row_ids"])), row["audio_sha256"],
        )
        return Ticket(
            row["ticket_id"], item, row["stage"], row["revision"], row["route"],
            row["prompt_sha256"], row["status"], row["created_ms"],
            row["updated_ms"], row["superseded_by"], row["note"] or "",
        )

    def _get(self, ticket_id: str) -> Ticket:
        row = self.db.execute("SELECT * FROM tickets WHERE ticket_id=?", (ticket_id,)).fetchone()
        if not row:
            raise KeyError(ticket_id)
        return self._row_ticket(row)

    def get(self, ticket_id: str) -> Ticket:
        return self._get(ticket_id)

    def _latest(self, item_id: str, stage: str) -> Ticket | None:
        row = self.db.execute(
            "SELECT * FROM tickets WHERE item_id=? AND stage=? ORDER BY revision DESC LIMIT 1",
            (item_id, stage),
        ).fetchone()
        return self._row_ticket(row) if row else None

    def latest(self, item_id: str, stage: str) -> Ticket | None:
        return self._latest(item_id, stage)

    def dispatch(self, item: WorkItem, stage: str, route: str, prompt_sha256: str, now_ms: int) -> Ticket:
        """Return an existing ticket on repeat calls; never duplicate in-flight work."""
        self._validate_route(stage, route)
        latest = self._latest(item.item_id, stage)
        if latest:
            if latest.status != "superseded" and latest.prompt_sha256 == prompt_sha256 and latest.item == item:
                return latest
            raise ValueError("open scope differs or prompt changed; use an explicit revision/supersede path")
        return self._insert(item, stage, 1, route, prompt_sha256, now_ms)

    def _insert(self, item: WorkItem, stage: str, revision: int, route: str, prompt_sha256: str, now_ms: int) -> Ticket:
        self._validate_route(stage, route)
        if len(prompt_sha256) != 64:
            raise ValueError("prompt_sha256 must be a sha256 hex digest")
        ticket_id = uuid.uuid4().hex
        self.db.execute(
            """INSERT INTO tickets(ticket_id,item_id,stage,revision,route,package_id,task_id,row_ids,
               audio_sha256,prompt_sha256,status,created_ms,updated_ms)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (ticket_id, item.item_id, stage, revision, route, item.package_id, item.task_id,
             json.dumps(item.row_ids), item.audio_sha256, prompt_sha256, "open", now_ms, now_ms),
        )
        self.db.commit()
        latest = self._latest(item.item_id, stage)
        assert latest is not None
        return latest

    def mark_unknown(self, ticket_id: str, now_ms: int, note: str = "result_unknown") -> Ticket:
        self._get(ticket_id)
        self.db.execute(
            "UPDATE tickets SET status='unknown',note=?,updated_ms=? WHERE ticket_id=? AND status='open'",
            (note, now_ms, ticket_id),
        )
        self.db.commit()
        return self._get(ticket_id)

    def supersede(self, ticket_id: str, route: str, now_ms: int, reason: str) -> Ticket:
        """Explicitly replace an unfinished route after checking external state."""
        old = self._get(ticket_id)
        if old.status not in {"open", "unknown"} or not reason.strip():
            raise ValueError("only unfinished tickets can be superseded with a reason")
        max_rev = self.db.execute(
            "SELECT COALESCE(MAX(revision),0) FROM tickets WHERE item_id=? AND stage=?",
            (old.item.item_id, old.stage),
        ).fetchone()[0]
        self._insert(old.item, old.stage, max_rev + 1, route, old.prompt_sha256, now_ms)
        new_ticket = self._latest(old.item.item_id, old.stage)
        assert new_ticket is not None
        self.db.execute(
            "UPDATE tickets SET status='superseded',superseded_by=?,note=?,updated_ms=? WHERE ticket_id=?",
            (new_ticket.ticket_id, reason.strip(), now_ms, ticket_id),
        )
        self.db.commit()
        return new_ticket

    def record_receipt(self, receipt: Receipt, now_ms: int) -> Ticket:
        """Validate identity first; late receipts can close timed-out unknown work."""
        row = self.db.execute("SELECT * FROM tickets WHERE ticket_id=?", (receipt.ticket_id,)).fetchone()
        if not row:
            raise KeyError(receipt.ticket_id)
        expected = (
            row["package_id"], row["task_id"], tuple(json.loads(row["row_ids"])),
            row["audio_sha256"], row["prompt_sha256"],
        )
        actual = (
            receipt.package_id, receipt.task_id, tuple(receipt.row_ids),
            receipt.audio_sha256, receipt.prompt_sha256,
        )
        if actual != expected:
            raise ValueError("receipt identity does not match ticket")
        if row["status"] == "superseded":
            raise ValueError("superseded ticket is not the current listening scope")
        payload = json.dumps(receipt.payload, ensure_ascii=False, sort_keys=True)
        if row["status"] == "verified":
            if row["receipt_json"] != payload:
                raise ValueError("verified receipt cannot be rewritten")
            return self._get(receipt.ticket_id)
        self.db.execute(
            "UPDATE tickets SET status='verified',note='',receipt_json=?,updated_ms=? WHERE ticket_id=?",
            (payload, now_ms, receipt.ticket_id),
        )
        self.db.commit()
        return self._get(receipt.ticket_id)

    def is_verified(self, item_id: str, stage: str) -> bool:
        latest = self._latest(item_id, stage)
        return bool(latest and latest.status == "verified")

    def close(self) -> None:
        self.db.close()
