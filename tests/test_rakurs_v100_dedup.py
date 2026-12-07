"""V100.6: exact live coverage, no fabricated archive rows."""
import os
import sys
import unittest
from pathlib import Path
from collections import deque
from unittest.mock import patch, MagicMock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import full_register_scan as scan, candidate_capture as cc, poll_worker as pw, paired_capture as pc

APP={key:"YES" for key in pc.APPROVALS}
APP.update(RAKURS_WIDE_PAIRED_APPROVED="YES",RAKURS_WIDE_COUNTERS_APPROVED="YES",
           RAKURS_PAIRED_COUNTERS_APPROVED="YES",RAKURS_COVERAGE_DEDUP_APPROVED="YES",
           RAKURS_RAW_REGISTER_EVENTS_APPROVED="NO")

def device(i=1):
    return dict(id=i,device_key=f"deye_inverter_{i}",gateway_ip="192.168.89.106",
                gateway_port=50006,transport="rtu_tcp",slave_id=i,timeout_ms=2500)

def payload(cfg):
    return dict(device_key=cfg["device_key"],slave_id=cfg["slave_id"],quality="good",
                frames=[dict(function_code=cfg["function_code"],start_address=cfg["register_address"],
                             requested_count=cfg["register_count"],status="ok")],fields=[],signals=[])

class DedupTest(unittest.TestCase):
    def setUp(self):
        self.d=device()
        self.power=(scan.identity(self.d),115.)
        self.counter=(scan.identity(self.d),130.)
        for cm in (patch.dict(os.environ,APP),patch.object(scan.persistent_rtu,"enabled",True),
                   patch.object(scan.persistent_rtu,"quarantined",return_value=False)):
            cm.start()
            self.addCleanup(cm.stop)

    def test_exact_containment_and_expiry(self):
        for fc,a,n,expected in ((3,584,125,115.),(3,650,10,115.),(3,210,8,115.),
                (3,500,43,130.),(3,516,2,130.),(3,542,2,None),(3,583,2,None),
                (3,217,2,None),(4,584,1,None),(3,708,2,None),(3,584,0,None)):
            self.assertEqual(scan.coverage_until(self.d,fc,a,n,self.power,self.counter,100.),expected)
        self.assertIsNone(scan.coverage_until(self.d,3,584,1,self.power,self.counter,115.))
        self.assertIsNone(scan.coverage_until(dict(self.d,gateway_port=50007),3,584,1,self.power,self.counter,100.))
        with patch.dict(os.environ,{"RAKURS_COVERAGE_DEDUP_APPROVED":"NO"}):
            self.assertIsNone(scan.coverage_until(self.d,3,516,2,self.power,self.counter,100.))

    def test_candidate_scheduled_and_manual(self):
        plan=[dict(function_code=fc,start_address=a,register_count=n,field_keys=[])
              for fc,a,n in ((3,588,2),(3,516,2),(3,543,2),(4,588,1))]
        db=MagicMock()
        db.cursor.return_value.__enter__.return_value.fetchone.return_value={"enabled":1}
        for manual in (False,True):
            with patch.object(cc,"plan_candidate_reads",return_value={"requests":plan}), \
                 patch.object(cc,"ready_devices",return_value=[self.d]), \
                 patch.object(cc,"monotonic",return_value=100.), \
                 patch.object(cc,"normalize",side_effect=lambda p:p), \
                 patch.object(cc,"poll_probe",side_effect=payload) as probe, \
                 patch.object(cc,"persist",return_value={"poll_id":1,"status":"saved"}) as save, \
                 patch.object(scan,"capture_supplemental",return_value={}), \
                 patch.dict(os.environ,{"RAKURS_FULL_REGISTER_SCAN_APPROVED":"YES"}):
                r=cc.capture_candidate_groups(db,self.d,checkpoint=lambda:None,
                    permit=(lambda:True) if manual else None,
                    power_credit=lambda:self.power,counter_credit=lambda:self.counter)
            self.assertEqual(r["state"],"complete")
            self.assertEqual(r["covered_groups"],0 if manual else 2)
            self.assertEqual(probe.call_count,4 if manual else 2)
            self.assertEqual(save.call_count,probe.call_count)
            self.assertTrue(r["cycle_id"].startswith("v64g_" if manual else "v100g_"))
            self.assertEqual(r["planned_groups"],r["archived_groups"]+r["covered_groups"])

    def test_ordinary_group_retained_and_priority_skipped(self):
        state=scan.Sweep()
        state.queue=deque([(672,2,0.),(708,2,0.)])
        with patch.object(scan,"_STATES",{scan.identity(self.d):state}), \
             patch.object(state,"priority_cycle",return_value=deque([(587,8),(500,1),(552,7)])), \
             patch.object(scan,"ready_devices",return_value=[self.d]), \
             patch.object(scan,"monotonic",return_value=100.), \
             patch.object(scan,"poll_probe",side_effect=payload) as probe, \
             patch.object(scan,"persist",return_value={"status":"saved"}), \
             patch.object(scan,"MAX_REQUESTS",2):
            r=scan.capture_supplemental(None,self.d,deadline=130,permit=lambda:True,
                 checkpoint=lambda:None,power_credit=lambda:self.power,counter_credit=lambda:self.counter)
        self.assertEqual(r["coverage_priority_skipped"],2)
        self.assertEqual(r["coverage_ordinary_skipped"],1)
        self.assertEqual([(c.args[0]["register_address"],c.args[0]["register_count"])
                          for c in probe.call_args_list],[(552,7),(708,2)])
        self.assertIn((672,2,115.),state.queue)
        self.assertNotIn(672,state.observed)

    def test_scheduler_invalidates_previous_power_credit(self):
        scheduler=pw.FastPairedScheduler(15)
        good=dict(layout="wide_v100",state="complete",attempted=4,saved=4,good=4)
        bad=dict(layout="wide_v100",state="partial",attempted=2,saved=2,good=1)
        with patch.object(pw,"ready_devices",return_value=[self.d,device(2)]), \
             patch.object(pc,"capture_paired_snapshot",side_effect=[good,bad]), \
             patch.object(pw.time,"monotonic",return_value=100.), \
             patch.dict(os.environ,{"RAKURS_PAIRED_COUNTERS_APPROVED":"NO"}):
            scheduler.tick(None)
            self.assertEqual(scheduler.power_credit(1),self.power)
            scheduler.next_due=0
            scheduler.tick(None)
            self.assertIsNone(scheduler.power_credit(1))

if __name__=="__main__":
    unittest.main(verbosity=2)
