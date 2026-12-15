"""Hourly counter scheduler: synthetic clocks and mocked transport only."""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import poll_worker as pw, paired_capture as pc

BOUNDARY=datetime(2026,12,15,7,tzinfo=timezone.utc)
PAIR=((1,"master"),(2,"slave"))
DEVICES=[{"id":i,"device_key":f"deye_inverter_{i}","slave_id":i,
          "transport":"rtu_tcp","timeout_ms":1000} for i in (1,2)]
COMPLETE={"layout":"counters_v100","state":"complete","attempted":2,"saved":2,"good":2}


class HourlySchedulerTests(unittest.TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.cursor=self.db.cursor.return_value.__enter__.return_value
        self.cursor.fetchone.side_effect=lambda: self.rows.pop(0)
        self.rows=[{"enabled":1},None]
        self.clock=pw.FastPairedScheduler(10)
        self.capture=MagicMock(return_value=dict(COMPLETE))
        for p in (
            patch.dict(os.environ,{"RAKURS_HOURLY_COUNTERS_APPROVED":"YES"},clear=True),
            patch.object(pw.persistent_rtu,"quarantined",return_value=False),
            patch.object(pw,"ready_devices",return_value=DEVICES),
            patch.object(pc,"pair_identity",return_value=PAIR),
            patch.object(pc,"counter_pair_approved",return_value=True),
            patch.object(pc,"capture_paired_snapshot",self.capture)):
            p.start()
            self.addCleanup(p.stop)

    def test_one_attempt_at_hour_and_no_duplicate(self):
        report=self.clock.tick_hourly_counters(self.db,now=BOUNDARY)
        self.assertEqual(report,COMPLETE)
        self.capture.assert_called_once()
        self.assertEqual(self.capture.call_args.kwargs["hour_boundary"],BOUNDARY)
        self.assertTrue(self.capture.call_args.kwargs["counters"])
        self.assertEqual(set(self.clock.counter_credits),{1,2})
        self.assertIsNone(self.clock.tick_hourly_counters(self.db,now=BOUNDARY+timedelta(seconds=2)))
        self.assertIsNone(self.clock.tick_hourly_counters(self.db,now=BOUNDARY-timedelta(hours=1)))
        self.capture.assert_called_once()

    def test_opt_in_and_late_windows(self):
        self.assertIsNone(self.clock.tick_hourly_counters(self.db,now=BOUNDARY+timedelta(seconds=15)))
        self.assertIsNone(self.clock.tick_hourly_counters(self.db,now=BOUNDARY-timedelta(seconds=1)))
        with patch.dict(os.environ,{"RAKURS_HOURLY_COUNTERS_APPROVED":"NO"}):
            self.assertIsNone(self.clock.tick_hourly_counters(self.db,now=BOUNDARY))
        self.capture.assert_not_called()
        self.db.cursor.assert_not_called()

    def test_disabled_or_quarantined(self):
        with patch.object(pw.persistent_rtu,"quarantined",return_value=True):
            self.assertIsNone(self.clock.tick_hourly_counters(self.db,now=BOUNDARY))
        self.rows=[{"enabled":0}]
        self.assertIsNone(self.clock.tick_hourly_counters(self.db,now=BOUNDARY))
        self.capture.assert_not_called()

    def test_archived_partial_or_complete_attempt_prevents_retry(self):
        self.rows=[{"enabled":1},{"id":1234}]
        self.assertIsNone(self.clock.tick_hourly_counters(self.db,now=BOUNDARY))
        self.assertIn("poll_uid LIKE",self.cursor.execute.call_args.args[0])
        self.assertEqual(self.cursor.execute.call_args.args[1],("v200h!_2026121507!_%",))
        self.capture.assert_not_called()
        self.assertEqual(self.clock.hourly_last_attempt,BOUNDARY)

    def test_failed_attempt_does_not_earn_counter_credit(self):
        self.capture.return_value=dict(COMPLETE,state="partial",attempted=1,saved=1,good=0)
        report=self.clock.tick_hourly_counters(self.db,now=BOUNDARY)
        self.assertEqual(report["state"],"partial")
        self.assertEqual(self.clock.counter_credits,{})
        self.assertIsNone(self.clock.tick_hourly_counters(self.db,now=BOUNDARY+timedelta(seconds=4)))
        self.capture.assert_called_once()

    def test_next_hour_is_independent(self):
        self.clock.tick_hourly_counters(self.db,now=BOUNDARY)
        self.rows=[{"enabled":1},None]
        self.clock.tick_hourly_counters(self.db,now=BOUNDARY+timedelta(hours=1))
        self.assertEqual(self.capture.call_count,2)


class HourlyBatchTests(unittest.TestCase):
    def test_capture_keeps_physical_times_and_tags_batch(self):
        class Frozen(datetime):
            @classmethod
            def now(cls,tz=None):
                return cls(2026,12,15,7,0,1,tzinfo=timezone.utc)
        hour=Frozen(2026,12,15,7,tzinfo=timezone.utc)
        db=MagicMock()
        db.cursor.return_value.__enter__.return_value.fetchone.return_value={"enabled":1}
        stamps=["2026-12-15T07:00:02.123456Z","2026-12-15T07:00:03.234567Z"]
        payloads=[{"device_key":d["device_key"],"slave_id":d["slave_id"],
                   "observed_at_utc":t,"quality":"good","fields":[],"signals":[],
                   "frames":[{"function_code":3,"start_address":500,"requested_count":43,
                              "captured_at_utc":t,"status":"ok"}]}
                  for d,t in zip(DEVICES,stamps)]
        with patch.dict(os.environ,{"RAKURS_HOURLY_COUNTERS_APPROVED":"YES"},clear=True), \
             patch.object(pc,"datetime",Frozen), \
             patch.object(pc,"approved",return_value=True), \
             patch.object(pc,"wide_approved",return_value=True), \
             patch.object(pc,"counter_pair_approved",return_value=True), \
             patch.object(pc,"pair_identity",return_value=PAIR), \
             patch.object(pc,"ready_devices",return_value=DEVICES), \
             patch.object(pc.persistent_rtu,"quarantined",return_value=False), \
             patch.object(pc.capture_outbox,"active",None), \
             patch.object(pc,"poll_probe",side_effect=payloads) as read, \
             patch.object(pc,"normalize",side_effect=lambda p:p), \
             patch.object(pc,"persist",return_value={"status":"saved"}) as persist:
            report=pc.capture_paired_snapshot(db,DEVICES,counters=True,hour_boundary=hour)
        self.assertEqual(report["state"],"complete")
        self.assertEqual(report["good"],2)
        self.assertRegex(report["batch"],r"^v200h_2026121507_[0-9a-f]{32}$")
        for i,call in enumerate(persist.call_args_list):
            saved=call.args[1]
            self.assertEqual(saved["poll_uid"],report["batch"]+f"_{i+1:02d}")
            self.assertEqual(saved["observed_at_utc"],stamps[i])
            self.assertEqual(saved["frames"][0]["captured_at_utc"],stamps[i])
            config=read.call_args_list[i].args[0]
            self.assertEqual((config["function_code"],config["register_address"],config["register_count"]),(3,500,43))
            self.assertTrue(config["counter_snapshot"])

    def test_boundary_requires_explicit_approval_and_counter_mode(self):
        with patch.dict(os.environ,{},clear=True):
            with self.assertRaises(ValueError):
                pc.capture_paired_snapshot(None,DEVICES,counters=True,hour_boundary=BOUNDARY)
        with patch.dict(os.environ,{"RAKURS_HOURLY_COUNTERS_APPROVED":"YES"},clear=True):
            with self.assertRaises(ValueError):
                pc.capture_paired_snapshot(None,DEVICES,counters=False,hour_boundary=BOUNDARY)
            with self.assertRaises(ValueError):
                pc.capture_paired_snapshot(None,DEVICES,counters=True,hour_boundary=BOUNDARY+timedelta(seconds=1))


if __name__=="__main__":
    unittest.main()
