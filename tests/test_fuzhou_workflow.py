import unittest

from src.fuzhou_workflow import (
    Action,
    ListeningLedger,
    Permission,
    Receipt,
    RowState,
    Snapshot,
    WorkItem,
    authorize,
    compare_snapshots,
)


H = "a" * 64
P = "b" * 64


class ListeningTest(unittest.TestCase):
    def setUp(self):
        self.ledger = ListeningLedger()
        self.item = WorkItem("ep-1", "pkg", "task", (1, 2), H)

    def tearDown(self):
        self.ledger.close()

    def receipt(self, ticket_id, audio=H):
        return Receipt(ticket_id, "pkg", "task", (1, 2), audio, P, {"heard": ["o"]})

    def test_dispatch_is_idempotent_across_routes(self):
        first = self.ledger.dispatch(self.item, "A", "direct", P, 10)
        again = self.ledger.dispatch(self.item, "A", "relay", P, 20)
        self.assertEqual(first.ticket_id, again.ticket_id)
        with self.assertRaises(ValueError):
            self.ledger.dispatch(self.item, "A", "relay", "c" * 64, 30)

    def test_receipt_identity_mismatch_is_rejected(self):
        ticket = self.ledger.dispatch(self.item, "A", "direct", P, 10)
        with self.assertRaises(ValueError):
            self.ledger.record_receipt(self.receipt(ticket.ticket_id, audio="d" * 64), 20)
        self.assertFalse(self.ledger.is_verified("ep-1", "A"))

    def test_late_receipt_closes_unknown_and_duplicate_is_idempotent(self):
        ticket = self.ledger.dispatch(self.item, "A", "relay", P, 10)
        self.ledger.mark_unknown(ticket.ticket_id, 20)
        receipt = self.receipt(ticket.ticket_id)
        done = self.ledger.record_receipt(receipt, 30)
        again = self.ledger.record_receipt(receipt, 40)
        self.assertEqual(done.status, "verified")
        self.assertEqual(again.updated_ms, 30)
        self.assertTrue(self.ledger.is_verified("ep-1", "A"))

    def test_explicit_supersede_switches_route_without_rewriting_history(self):
        old = self.ledger.dispatch(self.item, "A", "relay", P, 10)
        self.ledger.mark_unknown(old.ticket_id, 20)
        new = self.ledger.supersede(old.ticket_id, "direct", 30, "transport uncertain; route switched")
        self.assertEqual(new.revision, 2)
        self.assertEqual(new.status, "open")
        retired = self.ledger.get(old.ticket_id)
        self.assertEqual(retired.status, "superseded")
        self.assertEqual(retired.superseded_by, new.ticket_id)
        self.assertIn("route switched", retired.note)
        with self.assertRaises(ValueError):
            self.ledger.record_receipt(self.receipt(old.ticket_id), 40)
        self.ledger.record_receipt(self.receipt(new.ticket_id), 50)
        self.assertTrue(self.ledger.is_verified("ep-1", "A"))


class PermissionTest(unittest.TestCase):
    def test_login_and_read_do_not_grant_write_or_save(self):
        grants = frozenset({Permission.LOGIN, Permission.READ_LIST, Permission.READ_EDITOR})
        self.assertTrue(authorize(Action.READ_EDITOR, grants).allowed)
        decision = authorize(Action.SAVE, grants, target_scope=(1,), approved_scope=(1,), preflight_passed=True, manual_reviewed=True)
        self.assertFalse(decision.allowed)

    def test_save_and_submit_are_independent(self):
        grants = frozenset({Permission.SAVE})
        self.assertTrue(authorize(Action.SAVE, grants, target_scope=(1,), approved_scope=(1,), preflight_passed=True, manual_reviewed=True).allowed)
        self.assertFalse(authorize(Action.SUBMIT, grants, target_scope=(1,), approved_scope=(1,)).allowed)

    def test_scope_and_manual_gates_cannot_be_skipped(self):
        grants = frozenset({Permission.SAVE})
        self.assertFalse(authorize(Action.SAVE, grants, target_scope=(1, 2), approved_scope=(1,), preflight_passed=True, manual_reviewed=True).allowed)
        self.assertFalse(authorize(Action.SAVE, grants, target_scope=(1,), approved_scope=(1,), preflight_passed=True, manual_reviewed=False).allowed)


def row(stable_id, text, source=None):
    return RowState(stable_id, source or (stable_id,), 0, 1000, text)


def snap(rows):
    return Snapshot("pkg", "task", H, tuple(rows))


class ReconcileTest(unittest.TestCase):
    def test_three_way_classification(self):
        saved = snap([row("a", "old"), row("b", "old"), row("c", "old"), row("d", "old")])
        live = snap([row("a", "new"), row("b", "old"), row("c", "remote"), row("d", "remote")])
        local = snap([row("a", "new"), row("b", "new"), row("c", "old"), row("d", "local")])
        report = compare_snapshots(saved, live, local, ("a", "b", "c", "d"))
        self.assertEqual(report.classifications, {
            "a": "ALREADY_APPLIED", "b": "LOCAL_ONLY",
            "c": "REMOTE_ONLY", "d": "CONFLICT",
        })
        self.assertEqual(report.local_only_ids, ("b",))

    def test_protected_change_blocks_local_increment(self):
        saved = snap([row("a", "old"), row("outside", "keep")])
        live = snap([row("a", "old"), row("outside", "remote edit")])
        local = snap([row("a", "new"), row("outside", "keep")])
        report = compare_snapshots(saved, live, local, ("a",))
        self.assertTrue(report.blockers)
        self.assertEqual(report.local_only_ids, ())

    def test_unverified_or_unknown_stable_ids_are_blocked(self):
        saved = snap([row("a", "old")])
        report = compare_snapshots(saved, saved, saved, ("missing",))
        self.assertTrue(report.blockers)
        self.assertEqual(report.classifications["missing"], "UNVERIFIED")


if __name__ == "__main__":
    unittest.main()
