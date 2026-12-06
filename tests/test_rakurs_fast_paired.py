"""Offline tests: no database connections, sockets or equipment commands."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import poll_worker as worker
from standalone import paired_capture as paired
from standalone import candidate_capture as candidate
from standalone import full_register_scan as scan
from test_rakurs_paired_capture import device, reply


class FastPairedTests(unittest.TestCase):
    def setUp(self):
        self.devices = [device(1), device(2)]
        self.db = MagicMock()
        self.cur = self.db.cursor.return_value.__enter__.return_value
        self.cur.fetchone.return_value = {"enabled":1,"interval_seconds":60}
        self.now = 100.0
        self.env = patch.dict(os.environ, {k:"YES" for k in paired.APPROVALS} |
                              {"RAKURS_FAST_PAIRED_INTERVAL_SECONDS":"15",
                               "RAKURS_RAW_REGISTER_EVENTS_APPROVED":"NO"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_independent_cadence_and_no_catchup_burst(self):
        scheduler = worker.FastPairedScheduler(15)
        report = {"state":"complete","attempted":8,"saved":8,"good":8}
        with (
            patch.object(worker.time, "monotonic", side_effect=lambda:self.now),
            patch.object(worker, "ready_devices", return_value=self.devices),
            patch.object(paired, "capture_paired_snapshot", return_value=report) as capture,
        ):
            self.assertEqual(set(scheduler.tick(self.db)), {1,2})
            self.now=114.9
            self.assertEqual(scheduler.tick(self.db), {})
            self.now=115
            self.assertEqual(set(scheduler.tick(self.db)), {1,2})
            self.now=180
            scheduler.tick(self.db)
            scheduler.tick(self.db)
        self.assertEqual(capture.call_count,3)

    def test_failed_batch_no_credit_and_slow_batch_yields(self):
        scheduler=worker.FastPairedScheduler(15)
        def slow(*args, **kwargs):
            self.now+=20
            return {"state":"partial","attempted":1,"saved":1,"good":0}
        with (
            patch.object(worker.time,"monotonic",side_effect=lambda:self.now),
            patch.object(worker,"ready_devices",return_value=self.devices),
            patch.object(paired,"capture_paired_snapshot",side_effect=slow) as capture,
        ):
            self.assertEqual(scheduler.tick(self.db), {})
            self.assertEqual(scheduler.next_due,122)
            scheduler.tick(self.db)
            capture.assert_called_once()

    def test_approval_and_pair_required(self):
        scheduler=worker.FastPairedScheduler(15)
        with (
            patch.object(worker.time,"monotonic",side_effect=lambda:self.now),
            patch.object(worker,"ready_devices",return_value=self.devices[:1]),
            patch.object(paired,"capture_paired_snapshot") as capture,
        ):
            scheduler.tick(self.db)
            self.now=116
            with patch.dict(os.environ,{"RAKURS_PAIRED_SNAPSHOT_APPROVED":"NO"}):
                scheduler.tick(self.db)
            capture.assert_not_called()

    def test_interval_validation(self):
        for value, expected in (("0",0),("15",15),("60",60)):
            with patch.dict(os.environ,{"RAKURS_FAST_PAIRED_INTERVAL_SECONDS":value}):
                self.assertEqual(worker.fast_paired_interval(),expected)
        for value in ("1","9","61","-1","15.5",""):
            with patch.dict(os.environ,{"RAKURS_FAST_PAIRED_INTERVAL_SECONDS":value}):
                with self.assertRaises(ValueError):
                    worker.fast_paired_interval()

    def test_background_worker_passes_checkpoint_without_second_worker(self):
        capture=MagicMock(return_value={"state":"complete"})
        report={"state":"complete","attempted":8,"saved":8,"good":8}
        with (
            patch.object(worker,"manual_tick"),
            patch.object(worker,"runtime"),
            patch.object(worker,"ready_devices",return_value=self.devices),
            patch.object(worker.time,"monotonic",return_value=100.0),
            patch.object(worker.time,"sleep",side_effect=StopIteration),
            patch.object(paired,"capture_paired_snapshot",return_value=report) as fast,
        ):
            with self.assertRaises(StopIteration):
                worker.run_connected(self.db,capture)
            self.assertEqual(capture.call_count,2)
            for call in capture.call_args_list:
                self.assertTrue(callable(call.kwargs["checkpoint"]))
            fast.assert_called_once()

    def test_candidate_checkpoint_rechecks_admission(self):
        def disable():
            self.cur.fetchone.return_value={"enabled":0}
        with patch.object(candidate,"poll_probe") as probe:
            result=candidate.capture_candidate_groups(self.db,self.devices[0],
                                                       checkpoint=disable)
        self.assertEqual(result["state"],"disabled")
        probe.assert_not_called()

    def test_manual_never_calls_checkpoint(self):
        checkpoint=MagicMock()
        with patch.object(candidate,"poll_probe") as probe:
            result=candidate.capture_candidate_groups(self.db,self.devices[0],
                permit=lambda:False,checkpoint=checkpoint)
        self.assertEqual(result["state"],"disabled")
        checkpoint.assert_not_called()
        probe.assert_not_called()

    def test_supplemental_rechecks_after_checkpoint(self):
        dev=self.devices[0]
        allowed=[True]
        def disable():
            allowed[0]=False
        with (
            patch.object(scan,"_STATES",{}),
            patch.object(scan,"monotonic",return_value=100.0),
            patch.object(scan,"poll_probe") as probe,
        ):
            result=scan.capture_supplemental(self.db,dev,deadline=160,
                permit=lambda:allowed[0],checkpoint=disable)
        self.assertEqual(result["attempted_groups"],0)
        probe.assert_not_called()

    def test_candidate_checkpoint_between_archived_requests(self):
        dev=self.devices[0]
        plan={"requests":[{"function_code":3,"start_address":587,"register_count":8},
                          {"function_code":3,"start_address":587,"register_count":8}]}
        events=[]
        def probe(cfg):
            events.append("read")
            return reply(cfg)
        def persist(db,payload):
            events.append("archive")
            return {"status":"saved","poll_id":len(events)}
        with (
            patch.dict(os.environ,{"RAKURS_FULL_REGISTER_SCAN_APPROVED":"NO"}),
            patch.object(candidate,"plan_candidate_reads",return_value=plan),
            patch.object(candidate,"ready_devices",return_value=[dev]),
            patch.object(candidate,"poll_probe",side_effect=probe),
            patch.object(candidate,"persist",side_effect=persist),
        ):
            result=candidate.capture_candidate_groups(self.db,dev,
                checkpoint=lambda:events.append("fast"))
        self.assertEqual(result["state"],"complete")
        self.assertEqual(events,["fast","read","archive","fast","read","archive"])


if __name__=="__main__":
    unittest.main()
