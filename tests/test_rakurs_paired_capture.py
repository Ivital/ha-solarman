"""Paired capture is sequential, bounded and never writes hardware."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy" / "rakurs"))
from standalone import paired_capture as paired
from standalone.modbus_wire import crc16


def device(did):
    return dict(id=did, device_key=f"deye_inverter_{did}",
                gateway_ip="192.168.89.104", gateway_port=50004,
                transport="rtu_tcp", slave_id=did, timeout_ms=1000)


def rtu(body):
    return (body + crc16(body).to_bytes(2, "little")).hex()


def reply(config, *, timeout=False):
    slave = config["slave_id"]
    address = config["register_address"]
    count = config["register_count"]
    words = [0] * count
    stamp = "2026-12-05T12:00:00Z"
    return dict(device_key=config["device_key"], poll_uid="fixture_test",
                quality="partial" if timeout else "good",
                transport="gateway", wire_format="rtu", slave_id=slave,
                observed_at_utc=stamp, ingest_source="rakurs_poll_worker",
                fields=[], signals=[], frames=[dict(
                    function_code=3, start_address=address,
                    requested_count=count, captured_at_utc=stamp,
                    status="timeout" if timeout else "ok",
                    words=[] if timeout else words, bits=[],
                    request_hex=rtu(bytes([slave, 3]) + address.to_bytes(2, "big") + count.to_bytes(2, "big")),
                    response_hex=None if timeout else rtu(bytes([slave, 3, count * 2]) + bytes(count * 2)))])


class PairedCaptureTests(unittest.TestCase):
    def setUp(self):
        self.devices = [device(1), device(2)]
        self.db = MagicMock()
        self.cur = self.db.cursor.return_value.__enter__.return_value
        self.cur.fetchone.return_value = {"enabled": 1}
        self.env = patch.dict(os.environ, {k: "YES" for k in paired.APPROVALS} |
                              {"RAKURS_RAW_REGISTER_EVENTS_APPROVED": "NO"}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.ready = patch.object(paired, "ready_devices", return_value=self.devices).start()
        self.addCleanup(patch.stopall)
        self.probe = patch.object(paired, "poll_probe", side_effect=reply).start()
        self.persist = patch.object(paired, "persist", return_value={"status":"saved", "poll_id":1}).start()
        self.clock = patch.object(paired, "monotonic", return_value=100.0).start()

    def test_sequence_and_batch_identity(self):
        report = paired.capture_paired_snapshot(self.db, list(reversed(self.devices)))
        self.assertEqual((report["state"], report["attempted"], report["saved"], report["good"]),
                         ("complete", 8, 8, 8))
        configs = [call.args[0] for call in self.probe.call_args_list]
        self.assertEqual([(d["id"], d["register_address"], d["register_count"])
                          for d in configs], [(did, a, n) for a, n in paired.SPANS for did in (1, 2)])
        self.assertTrue(all(c["function_code"] == 3 for c in configs))
        self.assertEqual([c["power_snapshot"] for c in configs],
                         [False, False, False, False, True, True, True, True])
        payloads = [call.args[1] for call in self.persist.call_args_list]
        self.assertEqual([p["poll_uid"] for p in payloads],
                         [f'{report["batch"]}_{n:02d}' for n in range(1, 9)])
        self.assertTrue(all(p["ingest_source"] == "rakurs_full_scan" and not p["fields"]
                            and not p["signals"] for p in payloads))

    def test_opt_in_and_physical_pair(self):
        with patch.dict(os.environ, {"RAKURS_PAIRED_SNAPSHOT_APPROVED":"NO"}):
            self.assertEqual(paired.capture_paired_snapshot(self.db, self.devices)["state"], "not_approved")
        self.assertEqual(paired.capture_paired_snapshot(self.db, self.devices[:1])["state"], "not_a_pair")
        self.assertEqual(paired.capture_paired_snapshot(self.db,
                         [device(1), dict(device(2), slave_id=1)])["state"], "not_a_pair")
        self.probe.assert_not_called()
        self.persist.assert_not_called()

    def test_disable_after_heartbeat(self):
        self.cur.fetchone.side_effect = [{"enabled":1}, {"enabled":0}]
        report = paired.capture_paired_snapshot(self.db, self.devices, heartbeat=MagicMock())
        self.assertEqual(report["state"], "disabled")
        self.probe.assert_not_called()

    def test_changed_configuration(self):
        self.ready.return_value = [device(1), dict(device(2), gateway_port=50005)]
        self.assertEqual(paired.capture_paired_snapshot(self.db, self.devices)["state"],
                         "configuration_changed")
        self.probe.assert_not_called()

    def test_budget(self):
        self.clock.side_effect = [100.0, 111.5]
        self.assertEqual(paired.capture_paired_snapshot(self.db, self.devices)["state"], "deadline")
        self.probe.assert_not_called()

    def test_archive_real_timeout_then_stop(self):
        self.probe.side_effect = lambda config: reply(config, timeout=True)
        report = paired.capture_paired_snapshot(self.db, self.devices)
        self.assertEqual((report["state"], report["attempted"], report["saved"], report["good"]),
                         ("partial", 1, 1, 0))
        self.assertEqual(self.persist.call_args.args[1]["frames"][0]["status"], "timeout")

    def test_invalid_reply_not_archived(self):
        def wrong(config):
            data = reply(config)
            data["frames"][0]["response_hex"] = "01030200000000"
            return data
        self.probe.side_effect = wrong
        self.assertEqual(paired.capture_paired_snapshot(self.db, self.devices)["state"], "read_rejected")
        self.persist.assert_not_called()

    def test_sql_failure_propagates_no_retry(self):
        self.persist.side_effect = RuntimeError("database failure")
        with self.assertRaises(RuntimeError):
            paired.capture_paired_snapshot(self.db, self.devices)
        self.probe.assert_called_once()


class IdentityRefreshTests(unittest.TestCase):
    def setUp(self):
        PairedCaptureTests.setUp(self)
        patch.object(paired.persistent_rtu,"enabled",True).start()
        patch.object(paired.persistent_rtu,"quarantined",return_value=False).start()
        patch.dict(os.environ,{"RAKURS_WIDE_PAIRED_APPROVED":"YES"}).start()

    # Reuse the fixture, not the legacy paired-batch assertions.
    def test_identity_capture_and_timeout(self):
        self.assertEqual(paired.capture_identity_span(self.db,self.devices,2,11,8),"saved")
        config=self.probe.call_args.args[0]
        self.assertEqual((config["slave_id"],config["register_address"],config["register_count"]),(2,11,8))
        payload=self.persist.call_args.args[1]
        self.assertEqual(payload["ingest_source"],"rakurs_full_scan")
        self.assertEqual(payload["poll_uid"],"fixture_test")
        self.probe.side_effect=lambda config:reply(config,timeout=True)
        self.assertEqual(paired.capture_identity_span(self.db,self.devices,1,19,4),"partial")
        self.assertEqual(self.persist.call_args.args[1]["frames"][0]["status"],"timeout")

    def test_independent_recovery_preserves_archive_contract(self):
        self.assertEqual(paired.capture_recovery_span(self.db,self.devices,2),"saved")
        config=self.probe.call_args.args[0]
        self.assertEqual((config["slave_id"],config["register_address"],config["register_count"]),(2,584,125))
        self.assertTrue(config["wide_snapshot"])
        payload=self.persist.call_args.args[1]
        self.assertEqual(payload["poll_uid"],"fixture_test")
        self.assertEqual(payload["ingest_source"],"rakurs_full_scan")
        self.assertFalse(payload["fields"] or payload["signals"])
        self.probe.reset_mock()
        self.cur.fetchone.side_effect=[{"enabled":1},{"enabled":0}]
        self.assertEqual(paired.capture_recovery_span(self.db,self.devices,1,heartbeat=MagicMock()),"admission_changed")
        self.probe.assert_not_called()

    def test_identity_disable_and_admission(self):
        self.cur.fetchone.side_effect=[{"enabled":1},{"enabled":0}]
        self.assertEqual(paired.capture_identity_span(self.db,self.devices,1,0,8,heartbeat=MagicMock()),"admission_changed")
        self.probe.assert_not_called()
        with self.assertRaises(ValueError):
            paired.capture_identity_span(self.db,self.devices,1,584,125)

    def test_identity_fairness_and_spacing(self):
        scheduler=paired.IdentityRefreshScheduler()
        with patch.object(paired,"capture_identity_span",side_effect=["partial"]+["saved"]*20) as capture:
            for now in range(100,176,15):
                self.clock.return_value=now
                scheduler.tick(self.db)
                scheduler.tick(self.db)
            self.assertEqual([c.args[2:] for c in capture.call_args_list],list(paired.IDENTITY_ORDER))
            self.assertEqual(scheduler.due[(1,0,8)],130)
            self.clock.return_value=190
            scheduler.tick(self.db)
            self.assertEqual(capture.call_args.args[2:],(1,0,8))
            self.assertEqual(scheduler.due[(1,0,8)],190+paired.IDENTITY_REFRESH_SECONDS)
            self.clock.return_value=205
            paired.persistent_rtu.quarantined.return_value=True
            scheduler.tick(self.db)
            self.assertEqual(capture.call_count,7)



class PhaseQCompanionTests(unittest.TestCase):
    def setUp(self):
        IdentityRefreshTests.setUp(self)
        self.now=100.0
        self.clock.side_effect=lambda:self.now
        self.batch="v100p_"+"a"*32

    def test_exact_companions_after_unchanged_wide_batch(self):
        def capture(config):
            self.now+=0.2
            return reply(config)
        self.probe.side_effect=capture
        report=paired.capture_paired_snapshot(self.db,self.devices,phase_q_deadline=108)
        self.assertTrue(paired.complete_report(report))
        self.assertEqual((report["attempted"],report["good"],report["saved"]),(4,4,4))
        self.assertEqual(report["phase_q"],{1:"saved",2:"saved"})
        configs=[c.args[0] for c in self.probe.call_args_list]
        self.assertEqual([(c["id"],c["register_address"],c["register_count"]) for c in configs],
                         [(1,584,125),(2,584,125),(1,210,8),(2,210,8),(1,708,8),(2,708,8)])
        self.assertTrue(all(c["function_code"]==3 for c in configs))
        self.assertTrue(all(not c.get("wide_snapshot") and not c.get("power_snapshot") for c in configs[4:]))
        payloads=[c.args[1] for c in self.persist.call_args_list]
        self.assertEqual([p["poll_uid"] for p in payloads[:4]],
                         [f'{report["batch"]}_{n:02d}' for n in range(1,5)])
        self.assertEqual([p["poll_uid"] for p in payloads[4:]],
                         [f'v100q_{report["batch"][6:]}_{n:02d}' for n in (1,2)])
        self.assertTrue(all(p["ingest_source"]=="rakurs_full_scan" and not p["fields"] and not p["signals"]
                            for p in payloads))

    def test_no_budget_no_extra_request(self):
        report=paired.capture_paired_snapshot(self.db,self.devices,phase_q_deadline=100.5)
        self.assertTrue(paired.complete_report(report))
        self.assertEqual(report["phase_q"],{1:"deadline",2:"deadline"})
        self.assertEqual(self.probe.call_count,4)

    def test_per_slot_skew_budget_preserves_second_opportunity(self):
        def capture(config):
            self.now+=1.4 if config["register_address"]!=708 else 0.1
            return reply(config)
        self.probe.side_effect=capture
        report=paired.capture_paired_snapshot(self.db,self.devices,phase_q_deadline=108)
        self.assertTrue(paired.complete_report(report))
        self.assertEqual(report["phase_q"],{1:"skew_deadline",2:"saved"})
        self.assertEqual(self.probe.call_count,5)
        self.assertEqual(self.probe.call_args.args[0]["id"],2)

    def test_start_skew_and_completion_budget_are_independent(self):
        # Reproduce a slow-but-good four-frame core with a commissioned
        # 2.5-second network timeout. Both Q request starts fit inside 5 s,
        # even though reserving their timeouts against that same clock would
        # have incorrectly skipped them.
        for device in self.devices:
            device["timeout_ms"]=2500
        delays=iter((0.86,0.93,0.53,0.65,0.45,0.45))
        starts={}
        def capture(config):
            starts[config["id"],config["register_address"]]=self.now
            self.now+=next(delays)
            return reply(config)
        self.probe.side_effect=capture
        report=paired.capture_paired_snapshot(self.db,self.devices,phase_q_deadline=108)
        self.assertTrue(paired.complete_report(report))
        self.assertEqual(report["phase_q"],{1:"saved",2:"saved"})
        for slot in (1,2):
            skew=starts[slot,708]-starts[slot,584]
            self.assertGreater(skew,2.5)
            self.assertLess(skew,5.0)
            self.assertLessEqual(starts[slot,708]+2.5,108)
        self.assertEqual(self.probe.call_count,6)

    def test_skew_guard_rechecked_after_heartbeat(self):
        def beat(_):
            self.now=105.1
        result=paired.capture_phase_q_span(
            self.db,self.devices,1,batch=self.batch,deadline=109,
            start_deadline=105,heartbeat=beat)
        self.assertEqual(result,"skew_deadline")
        self.probe.assert_not_called()

    def test_completion_still_reserves_full_commissioned_timeout(self):
        self.devices[0]["timeout_ms"]=2500
        def beat(_):
            self.now=102.0
        result=paired.capture_phase_q_span(
            self.db,self.devices,1,batch=self.batch,deadline=104,
            start_deadline=105,heartbeat=beat)
        self.assertEqual(result,"deadline")
        self.probe.assert_not_called()

    def test_q_timeout_does_not_redefine_core_or_retry(self):
        quiet=[False]
        paired.persistent_rtu.quarantined.side_effect=lambda *args:quiet[0]
        def capture(config):
            if config["register_address"]==708:
                quiet[0]=True
                return reply(config,timeout=True)
            return reply(config)
        self.probe.side_effect=capture
        report=paired.capture_paired_snapshot(self.db,self.devices,phase_q_deadline=108)
        self.assertTrue(paired.complete_report(report))
        self.assertEqual(report["phase_q"],{1:"partial",2:"transport_deferred"})
        self.assertEqual(self.probe.call_count,5)
        self.assertEqual(self.persist.call_args.args[1]["frames"][0]["status"],"timeout")

    def test_incomplete_core_no_q_and_legacy_no_q(self):
        self.probe.side_effect=lambda c:reply(c,timeout=True)
        report=paired.capture_paired_snapshot(self.db,self.devices,phase_q_deadline=108)
        self.assertNotIn("phase_q",report)
        self.assertEqual(self.probe.call_count,1)
        self.probe.reset_mock(side_effect=True)
        self.probe.side_effect=reply
        with patch.dict(os.environ,{"RAKURS_WIDE_PAIRED_APPROVED":"NO"}):
            report=paired.capture_paired_snapshot(self.db,self.devices,phase_q_deadline=108)
        self.assertTrue(paired.complete_report(report))
        self.assertNotIn("phase_q",report)
        self.assertEqual(self.probe.call_count,8)

    def test_counter_pair_and_nonfast_pair_no_q(self):
        report=paired.capture_paired_snapshot(self.db,self.devices)
        self.assertTrue(paired.complete_report(report))
        self.assertNotIn("phase_q",report)
        self.assertEqual(self.probe.call_count,4)
        self.probe.reset_mock()
        with patch.dict(os.environ,{"RAKURS_PAIRED_COUNTERS_APPROVED":"YES",
                                   "RAKURS_WIDE_COUNTERS_APPROVED":"YES"}):
            report=paired.capture_paired_snapshot(self.db,self.devices,counters=True,phase_q_deadline=108)
        self.assertEqual(report["layout"],"counters_v100")
        self.assertEqual(report["good"],2)
        self.assertNotIn("phase_q",report)
        self.assertEqual(self.probe.call_count,2)

    def test_fresh_admission_and_exact_uid(self):
        self.cur.fetchone.side_effect=[{"enabled":1},{"enabled":0}]
        state=paired.capture_phase_q_span(self.db,self.devices,1,batch=self.batch,deadline=104,
                                          start_deadline=105,heartbeat=MagicMock())
        self.assertEqual(state,"admission_changed")
        self.probe.assert_not_called()
        with self.assertRaises(ValueError):
            paired.capture_phase_q_span(self.db,self.devices,1,batch="v100q_"+"a"*32,deadline=104,start_deadline=105)

    def test_deferred_phase_q_companions_respect_skew_and_deadline(self):
        for device in self.devices:
            device["timeout_ms"]=2500
        def capture(config):
            self.now+=0.45
            return reply(config)
        self.probe.side_effect=capture
        report=paired.capture_paired_snapshot(self.db,self.devices,phase_q_deadline=None)
        self.assertTrue(paired.complete_report(report))
        self.assertNotIn("phase_q",report)
        self.assertEqual(set(report["power_started"]),{1,2})
        self.now=103.3
        result=paired.capture_phase_q_companions(
            self.db,self.devices,batch=report["batch"],
            power_started=report["power_started"],deadline=108.0)
        self.assertEqual(result,{1:"saved",2:"saved"})
        payloads=[c.args[1] for c in self.persist.call_args_list]
        self.assertEqual([p["poll_uid"] for p in payloads[4:]],
                         [f'v100q_{report["batch"][6:]}_{n:02d}' for n in (1,2)])


class PairedPriorityCreditTests(unittest.TestCase):
    def test_credit_exact_device_and_expiry(self):
        from standalone import full_register_scan as scan
        dev=device(1)
        credit=(scan.identity(dev),160.0)
        with patch.dict(os.environ,{"RAKURS_PAIRED_SNAPSHOT_APPROVED":"YES"}):
            self.assertEqual(scan.credited_priorities(dev,credit,120),frozenset(paired.SPANS))
            self.assertFalse(scan.credited_priorities(device(2),credit,120))
            self.assertFalse(scan.credited_priorities(dict(dev,gateway_port=50005),credit,120))
            self.assertFalse(scan.credited_priorities(dev,credit,160))
            self.assertFalse(scan.credited_priorities(dev,None,120))
        with patch.dict(os.environ,{"RAKURS_PAIRED_SNAPSHOT_APPROVED":"NO"}):
            self.assertFalse(scan.credited_priorities(dev,credit,120))

    def test_supplemental_exact_skip_preserves_identity_and_fallback(self):
        from standalone import full_register_scan as scan
        from collections import deque
        dev=device(1)
        spans=[(0,8),(11,8),(19,4),*paired.SPANS,(586,2),(590,5),(100,1)]
        for enabled in (False,True):
            state=scan.Sweep()
            with (
                patch.dict(os.environ,{k:"YES" for k in paired.APPROVALS} |
                           {"RAKURS_RAW_REGISTER_EVENTS_APPROVED":"NO"}),
                patch.object(scan,"_STATES",{scan.identity(dev):state}),
                patch.object(state,"priority_cycle",return_value=deque(spans)),
                patch.object(state,"next",return_value=None),
                patch.object(scan,"monotonic",return_value=100.0),
                patch.object(scan,"ready_devices",return_value=[dev]),
                patch.object(scan,"poll_probe",side_effect=reply) as probe,
                patch.object(scan,"persist",return_value={"status":"saved","poll_id":1}),
            ):
                credit=(scan.identity(dev),160.0) if enabled else None
                report=scan.capture_supplemental(None,dev,deadline=160,permit=lambda:True,
                                                 paired_credit=credit)
                actual=[(c.args[0]["register_address"],c.args[0]["register_count"])
                        for c in probe.call_args_list]
                expected=[g for g in spans if not enabled or g not in paired.SPANS]
                self.assertEqual(actual,expected)
                self.assertEqual(report["paired_priority_skipped"],4 if enabled else 0)

    def test_periodic_worker_only_complete_batch_gets_credit(self):
        from standalone import poll_worker as worker
        from standalone import full_register_scan as scan
        devices=[device(1),device(2)]
        for state,good in (("complete",8),("partial",3),("complete",7)):
            db=MagicMock()
            db.cursor.return_value.__enter__.return_value.fetchone.return_value={
                "enabled":1,"interval_seconds":60}
            capture=MagicMock(return_value={"state":"complete"})
            with (
                patch.dict(os.environ,{"RAKURS_PAIRED_SNAPSHOT_APPROVED":"YES"}),
                patch.object(worker,"manual_tick"),
                patch.object(worker,"ready_devices",return_value=devices),
                patch.object(worker,"runtime"),
                patch.object(worker.time,"monotonic",return_value=100.0),
                patch.object(worker.time,"sleep",side_effect=StopIteration),
                patch.object(paired,"capture_paired_snapshot",return_value={
                    "state":state,"attempted":8,"saved":good,"good":good}),
            ):
                with self.assertRaises(StopIteration):
                    worker.run_connected(db,capture)
            self.assertEqual(capture.call_count,2)
            for dev,call in zip(devices,capture.call_args_list):
                if state=="complete" and good==8:
                    self.assertEqual(call.kwargs["paired_credit"],(scan.identity(dev),160.0))
                else:
                    self.assertNotIn("paired_credit",call.kwargs)


if __name__ == "__main__":
    unittest.main()
