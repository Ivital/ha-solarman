"""Queue contract regressions; no real database or physical archive writes."""
from datetime import date
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/rakurs"))
from standalone import import_jobs as q

BATCH = "a"*64
PLAN = "b"*64
TOKEN = "c"*64
DAY = date(2025, 1, 1)


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.cur = self.db.cursor.return_value.__enter__.return_value
        self.cur.rowcount = 1

    def test_transition_contract(self):
        self.assertEqual(q.next_phase("audit", True, plan=PLAN), ("approval", "waiting"))
        self.assertEqual(q.next_phase("audit", True), ("verify", "queued"))
        self.assertEqual(q.next_phase("apply", True), ("verify", "queued"))
        self.assertEqual(q.next_phase("apply", False), ("verify", "queued"))
        self.assertEqual(q.next_phase("verify", False), ("verify", "failed"))
        self.assertEqual(q.next_phase("verify", True), ("plan_refresh", "queued"))
        with self.assertRaises(ValueError):
            q.next_phase("apply", True, plan=PLAN)

    def test_enqueue_owner_and_idempotency(self):
        self.cur.fetchone.side_effect = [(7,), (7, "audit", "queued")]
        self.assertEqual(q.enqueue(self.db, BATCH, 7), ("audit", "queued"))
        self.assertIn("ON DUPLICATE KEY UPDATE", self.cur.execute.call_args_list[1].args[0])
        self.db.commit.assert_called_once()
        self.db.reset_mock()
        self.cur.fetchone.side_effect = [(8,)]
        with self.assertRaisesRegex(ValueError, "BATCH_NOT_OWNED"):
            q.enqueue(self.db, BATCH, 7)
        self.db.rollback.assert_called_once()

    def test_approve_checks_owner_and_exact_plan(self):
        q.approve(self.db, BATCH, 7, PLAN)
        self.assertEqual(self.cur.execute.call_args.args[1], (BATCH, 7, PLAN))
        self.cur.rowcount = 0
        with self.assertRaisesRegex(ValueError, "STALE_APPROVAL"):
            q.approve(self.db, BATCH, 7, PLAN)

    def test_expired_apply_claim_becomes_verify(self):
        self.cur.fetchone.return_value = (BATCH, "apply", "running", PLAN)
        with patch.object(q, "token_hex", return_value=TOKEN):
            self.assertEqual(q.claim(self.db), (BATCH, "verify", PLAN, TOKEN))
        self.assertEqual(self.cur.execute.call_args.args[1][0], "verify")
        self.assertIn("SKIP LOCKED", self.cur.execute.call_args_list[0].args[0])

    def test_stale_lease_cannot_finish(self):
        self.cur.rowcount = 0
        with self.assertRaisesRegex(ValueError, "STALE_LEASE"):
            q.finish(self.db, BATCH, "apply", TOKEN, True)
        self.db.rollback.assert_called_once()
        self.db.commit.assert_not_called()

    def test_plan_refresh_is_atomic_and_bounded(self):
        self.cur.executemany.side_effect = lambda *args: setattr(self.cur, "rowcount", 5)
        self.assertEqual(q.finish(self.db, BATCH, "plan_refresh", TOKEN, True,
                                  days=[DAY]), ("refresh", "queued"))
        rows = self.cur.executemany.call_args.args[1]
        self.assertEqual(rows, [(BATCH, DAY, s) for s in q.SUBSYSTEMS])
        self.db.commit.assert_called_once()
        self.db.reset_mock()
        self.cur.rowcount = 1
        self.cur.executemany.side_effect = lambda *args: setattr(self.cur, "rowcount", 4)
        with self.assertRaisesRegex(ValueError, "INCOMPLETE_STEP_PLAN"):
            q.finish(self.db, BATCH, "plan_refresh", TOKEN, True, days=[DAY])
        self.db.rollback.assert_called_once()
        for days in ([], [DAY, DAY], [date(2099, 1, 1)], [DAY.isoformat()]):
            with self.assertRaises(ValueError):
                q.affected_days(days)

    def test_failed_step_does_not_prevent_remaining_steps(self):
        for counts, state in (([("failed", 1), ("queued", 4)], "queued"),
                              ([("failed", 1), ("done", 4)], "failed"),
                              ([("done", 5)], "done")):
            self.cur.fetchone.return_value = ("refresh", "queued")
            self.cur.fetchall.return_value = counts
            self.assertEqual(q.finish_step(self.db, BATCH, DAY, "site", TOKEN,
                                          counts == [("done", 5)],
                                          error=None if counts == [("done", 5)] else "ROLLUP_FAILED"),
                             state)

    def test_retry_only_failed_steps_or_safe_phases(self):
        self.cur.fetchone.return_value = ("refresh", "failed")
        self.assertEqual(q.retry(self.db, BATCH, 7), "refresh")
        self.assertIn("AND state='failed'", self.cur.execute.call_args_list[1].args[0])
        self.cur.fetchone.return_value = ("apply", "failed")
        with self.assertRaisesRegex(ValueError, "JOB_NOT_RETRYABLE"):
            q.retry(self.db, BATCH, 7)


if __name__ == "__main__":
    unittest.main()
