"""Worker orchestration and strict backend output regression tests."""
from datetime import date
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/rakurs"))
from standalone import import_worker as w

BATCH, PLAN, TOKEN = ("a"*64, "b"*64, "c"*64)
DAY = date(2025, 1, 1)
VACANT = ('ARCHIVE_KEYS={"vacant":1}\nDECODER_DIRECT_INSERT=PASS\n'
          'ARCHIVE_WRITES=0\nPLAN_SHA256='+PLAN+'\n')
COMPLETE = ('ARCHIVE_KEYS={"present":1}\nARCHIVE_WRITES=0\n'
            'ARCHIVE_COMPLETE=PASS\nAFFECTED_DAYS=["2025-01-01"]\n')


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.db, self.backend = MagicMock(), MagicMock()

    def test_audit_and_verified_dates(self):
        self.assertEqual(w.audit_result(VACANT), PLAN)
        self.assertIsNone(w.audit_result(COMPLETE))
        self.assertEqual(w.verify_result(COMPLETE), (DAY,))
        for result in (VACANT, COMPLETE.replace("present", "conflict"),
                       COMPLETE+"ARCHIVE_WRITES=0\n", COMPLETE.replace("2025", "2099"),
                       COMPLETE.replace("ARCHIVE_WRITES=0", "ARCHIVE_WRITES=1")):
            with self.assertRaises(ValueError):
                w.verify_result(result)

    @patch.object(w.queue, "finish")
    @patch.object(w.queue, "claim")
    def test_audit_and_plan_are_separate(self, claim, finish):
        claim.return_value = (BATCH, "audit", None, TOKEN)
        self.backend.archive.return_value = VACANT
        self.assertTrue(w.run_once(self.db, self.backend))
        finish.assert_called_once_with(self.db, BATCH, "audit", TOKEN, True, error=None, plan=PLAN)
        self.backend.archive.assert_called_once_with("audit", BATCH, token=TOKEN)
        self.backend.reset_mock()
        finish.reset_mock()
        claim.return_value = (BATCH, "plan_refresh", PLAN, TOKEN)
        self.backend.archive.return_value = COMPLETE
        w.run_once(self.db, self.backend)
        finish.assert_called_once_with(self.db, BATCH, "plan_refresh", TOKEN, True,
                                       error=None, days=(DAY,))
        self.backend.archive.assert_called_once_with("verify", BATCH, token=TOKEN)

    @patch.object(w.queue, "finish")
    @patch.object(w.queue, "claim", return_value=(BATCH, "apply", PLAN, TOKEN))
    def test_ambiguous_apply_not_retried(self, claim, finish):
        self.backend.archive.side_effect = TimeoutError("not logged")
        w.run_once(self.db, self.backend)
        self.backend.archive.assert_called_once_with("apply", BATCH, PLAN, token=TOKEN)
        finish.assert_called_once_with(self.db, BATCH, "apply", TOKEN, False, error="BACKEND_FAILED")

    @patch.object(w.queue, "finish")
    @patch.object(w.queue, "claim", return_value=(BATCH, "verify", PLAN, TOKEN))
    def test_verify_fails_closed(self, claim, finish):
        self.backend.archive.return_value = VACANT
        w.run_once(self.db, self.backend)
        finish.assert_called_once_with(self.db, BATCH, "verify", TOKEN, False, error="BACKEND_FAILED")

    def test_stage_scope_and_actual_persistence(self):
        site = {"days":[DAY.isoformat()], "check_only":False,
                "store":{"inserted":0,"updated":1,"unchanged":0,"older_skipped":0}}
        w.stage_result(json.dumps(site), DAY, "site")
        for bad in (dict(site, check_only=True), dict(site, days=["2025-01-02"]),
                    dict(site, store=dict(site["store"], updated=0, older_skipped=1))):
            with self.assertRaises(ValueError):
                w.stage_result(json.dumps(bad), DAY, "site")
        with self.assertRaises(ValueError):
            w.stage_result("[]", DAY, "mppt")
        with self.assertRaises(ValueError):
            w.stage_result('{"calendar_days_stored":1,"failed_days":[]}', DAY, "calendar")
        w.stage_result('{"calendar_day":"2025-01-01","stored":true}\n'
                       '{"calendar_days_stored":1,"failed_days":[]}', DAY, "calendar")

    @patch.object(w.queue, "finish_step")
    @patch.object(w.queue, "claim_step", return_value=(DAY, "mppt", TOKEN))
    @patch.object(w, "next_refresh_batch", return_value=BATCH)
    @patch.object(w.queue, "claim", return_value=None)
    def test_failed_derived_is_recorded_without_primary_write(self, claim, next_batch, step, finish):
        self.backend.derived.return_value = "[]"
        w.run_once(self.db, self.backend)
        finish.assert_called_once_with(self.db, BATCH, DAY, "mppt", TOKEN, False,
                                       error="DERIVED_FAILED")
        self.backend.archive.assert_not_called()


if __name__ == "__main__":
    unittest.main()
