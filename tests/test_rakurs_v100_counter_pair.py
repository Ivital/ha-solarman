"""Paired counter capture/schedule: archive before credit, no duplicate wire I/O."""
from pathlib import Path
import os
import sys
import unittest
from unittest.mock import MagicMock, patch
from collections import deque

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import paired_capture as pc, poll_worker as pw, full_register_scan as scan

APP={key:"YES" for key in pc.APPROVALS}
APP.update(RAKURS_WIDE_PAIRED_APPROVED="YES",RAKURS_WIDE_COUNTERS_APPROVED="YES",
           RAKURS_PAIRED_COUNTERS_APPROVED="YES",RAKURS_RAW_REGISTER_EVENTS_APPROVED="NO")

def pair():
    return [dict(id=i,device_key=f"deye_inverter_{i}",gateway_ip="192.168.89.106",
                 gateway_port=50006,transport="rtu_tcp",slave_id=i,timeout_ms=2500) for i in (1,2)]

def payload(cfg, status="ok"):
    return dict(device_key=cfg["device_key"],slave_id=cfg["slave_id"],
                quality="good" if status=="ok" else "partial",
                frames=[dict(function_code=3,start_address=cfg["register_address"],
                             requested_count=cfg["register_count"],status=status)],fields=[],signals=[])

class CounterPairTests(unittest.TestCase):
    def test_physical_pair_exact_layout_and_partial(self):
        devices=pair()
        for fail in (False,True):
            db=MagicMock()
            db.cursor.return_value.__enter__.return_value.fetchone.return_value={"enabled":1}
            with patch.dict(os.environ,APP),patch.object(pc.persistent_rtu,"enabled",True), \
                 patch.object(pc.persistent_rtu,"quarantined",return_value=False), \
                 patch.object(pc,"ready_devices",return_value=devices), \
                 patch.object(pc,"normalize",side_effect=lambda p:p), \
                 patch.object(pc,"persist",return_value={"status":"saved","poll_id":1}) as save, \
                 patch.object(pc,"poll_probe",side_effect=lambda c:payload(c,"timeout" if fail and c["id"]==1 else "ok")) as probe:
                result=pc.capture_paired_snapshot(db,devices,counters=True)
            self.assertEqual(result["state"],"partial" if fail else "complete")
            self.assertEqual(result["layout"],"counters_v100")
            self.assertFalse(pc.complete_report(result))
            self.assertEqual(result["good"],0 if fail else 2)
            self.assertEqual(save.call_count,1 if fail else 2)
            for i,c in enumerate(probe.call_args_list,1):
                cfg=c.args[0]
                self.assertEqual((cfg["id"],cfg["register_address"],cfg["register_count"]),(i,500,43))
                self.assertTrue(cfg["counter_snapshot"])
                self.assertEqual(save.call_args_list[i-1].args[1]["poll_uid"],f'{result["batch"]}_{i:02d}')
            self.assertTrue(result["batch"].startswith("v100c_"))

    def test_explicit_approval_required(self):
        with patch.dict(os.environ,dict(APP,RAKURS_PAIRED_COUNTERS_APPROVED="NO")), \
             patch.object(pc.persistent_rtu,"enabled",True),patch.object(pc,"poll_probe") as probe:
            self.assertEqual(pc.capture_paired_snapshot(None,pair(),counters=True)["state"],"not_approved")
            probe.assert_not_called()

    def test_counter_scheduler_no_credit_for_partial_no_catchup(self):
        devices=pair()
        scheduler=pw.FastPairedScheduler(15)
        now=[100.]
        good=dict(layout="counters_v100",state="complete",attempted=2,saved=2,good=2)
        bad=dict(layout="counters_v100",state="partial",attempted=2,saved=2,good=1)
        with patch.dict(os.environ,APP),patch.object(pc.persistent_rtu,"enabled",True), \
             patch.object(pc.persistent_rtu,"quarantined",return_value=False), \
             patch.object(pw.time,"monotonic",side_effect=lambda:now[0]), \
             patch.object(pc,"capture_paired_snapshot",side_effect=[good,bad,good]) as capture:
            scheduler.tick_counters(None,devices)
            credit=scheduler.counter_credit(1)
            self.assertEqual(credit,(scan.identity(devices[0]),130.))
            scheduler.tick_counters(None,devices)
            self.assertEqual(capture.call_count,1)
            now[0]=130.
            scheduler.tick_counters(None,devices)
            self.assertIsNone(scheduler.counter_credit(1))
            self.assertEqual(capture.call_count,2)
            now[0]=500.
            scheduler.tick_counters(None,devices)
            self.assertEqual(capture.call_count,3)
            self.assertEqual(scheduler.counter_credit(1)[1],530.)
            scheduler.reset_counters()
            self.assertIsNone(scheduler.counter_credit(1))

    def test_credit_only_live_identity_and_full_containment(self):
        device=pair()[0]
        credit=(scan.identity(device),130.)
        with patch.dict(os.environ,APP),patch.object(pc.persistent_rtu,"enabled",True), \
             patch.object(pc.persistent_rtu,"quarantined",return_value=False):
            self.assertTrue(scan.counter_credit_valid(device,credit,100))
            self.assertFalse(scan.counter_credit_valid(device,credit,130))
            self.assertFalse(scan.counter_credit_valid(dict(device,gateway_port=50007),credit,100))
            for valid in (True,False):
                state=scan.Sweep()
                state.queue.clear()
                with patch.object(scan,"_STATES",{scan.identity(device):state}), \
                     patch.object(state,"priority_cycle",return_value=deque([(500,1),(529,7),(540,8),(552,7)])), \
                     patch.object(scan,"ready_devices",return_value=[device]), \
                     patch.object(scan,"monotonic",return_value=100.), \
                     patch.object(scan,"poll_probe",side_effect=payload) as probe, \
                     patch.object(scan,"persist",return_value={"status":"saved"}):
                    result=scan.capture_supplemental(None,device,deadline=130,permit=lambda:True,
                      counter_wide=True,counter_credit=lambda:credit if valid else None)
                calls=[(c.args[0]["register_address"],c.args[0]["register_count"]) for c in probe.call_args_list]
                self.assertEqual(calls,[(540,8),(552,7)] if valid else [(500,43),(540,8),(552,7)])
                self.assertEqual(result["paired_counter_priority_skipped"],3 if valid else 0)

if __name__=="__main__":
    unittest.main(verbosity=2)
