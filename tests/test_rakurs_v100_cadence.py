"""Independent counter deadline and alternating background order, opt-in only."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import poll_worker as pw, paired_capture as pc

APP={key:"YES" for key in pc.APPROVALS}
APP.update(RAKURS_WIDE_PAIRED_APPROVED="YES",RAKURS_WIDE_COUNTERS_APPROVED="YES",
           RAKURS_PAIRED_COUNTERS_APPROVED="YES",
           RAKURS_INDEPENDENT_COUNTER_CLOCK_APPROVED="YES",
           RAKURS_ALTERNATE_BACKGROUND_APPROVED="YES")

def pair():
    return [dict(id=i,device_key=f"deye_inverter_{i}",gateway_ip="192.168.89.106",
                 gateway_port=50006,transport="rtu_tcp",slave_id=i,timeout_ms=2500) for i in (1,2)]

class CadenceTest(unittest.TestCase):
    def setUp(self):
        self.devices=pair()
        self.clock=[100.]
        for cm in (patch.dict(os.environ,APP),
                   patch.object(pw.time,"monotonic",side_effect=lambda:self.clock[0]),
                   patch.object(pc.persistent_rtu,"enabled",True),
                   patch.object(pc.persistent_rtu,"quarantined",return_value=False),
                   patch.object(pw,"ready_devices",return_value=self.devices)):
            cm.start()
            self.addCleanup(cm.stop)

    def test_independent_counter_runs_between_power_deadlines(self):
        scheduler=pw.FastPairedScheduler(10)
        calls=[]
        def capture(db,devices,*,heartbeat=None,counters=False,phase_q_deadline=None):
            calls.append((self.clock[0],counters,phase_q_deadline))
            n=2 if counters else 4
            return dict(layout="counters_v100" if counters else "wide_v100",
                        state="complete",attempted=n,saved=n,good=n)
        with patch.object(pc,"capture_paired_snapshot",side_effect=capture):
            for t in (100,105,111,121,130,131,140,141,160,161):
                self.clock[0]=t
                scheduler.tick(None)
        self.assertEqual([t for t,c,q in calls if c],[100,130,160])
        self.assertEqual([t for t,c,q in calls if not c],[100,111,121,131,141,160])
        self.assertEqual([q for t,c,q in calls if c],[None,None,None])
        self.assertEqual([q for t,c,q in calls if not c],[None,119,129,139,149,None])
        self.assertEqual(scheduler.counter_next_due,190)

    def test_deferred_phase_q_runs_after_counters_and_midbatch_due(self):
        scheduler=pw.FastPairedScheduler(10)
        events=[]
        batch="v100p_"+"b"*32
        def capture(db,devices,*,heartbeat=None,counters=False,phase_q_deadline=None):
            events.append(("counters" if counters else "power",self.clock[0],phase_q_deadline))
            if counters:
                self.clock[0]+=1.2
                return dict(layout="counters_v100",state="complete",attempted=2,saved=2,good=2)
            self.clock[0]+=1.8
            return dict(layout="wide_v100",state="complete",attempted=4,saved=4,good=4,
                        batch=batch,power_started={1:100.0,2:100.6})
        def companions(db,devices,*,batch,power_started,deadline,slots=(1,2),heartbeat=None):
            events.append(("phase_q",self.clock[0],deadline,slots,batch))
            return {d:"saved" for d in slots}
        with patch.object(pc,"capture_paired_snapshot",side_effect=capture), \
             patch.object(pc,"capture_phase_q_companions",side_effect=companions):
            scheduler.tick(None)
        self.assertEqual(events,[
            ("power",100.0,None),
            ("counters",101.8,None),
            ("phase_q",103.0,108.0,(1,2),batch),
        ])
        # Future counter_next_due that elapses mid-batch keeps full Q budget and runs counters right after.
        events.clear()
        self.clock[0]=200.0
        scheduler.next_due=200.0
        scheduler.counter_next_due=201.9
        def capture_mid(db,devices,*,heartbeat=None,counters=False,phase_q_deadline=None):
            events.append(("counters" if counters else "power",self.clock[0],phase_q_deadline))
            if counters:
                self.clock[0]+=1.0
                return dict(layout="counters_v100",state="complete",attempted=2,saved=2,good=2)
            self.clock[0]+=2.0
            return dict(layout="wide_v100",state="complete",attempted=4,saved=4,good=4,
                        batch=batch,power_started={1:200.0,2:200.6},
                        phase_q={1:"saved",2:"saved"})
        with patch.object(pc,"capture_paired_snapshot",side_effect=capture_mid), \
             patch.object(pc,"capture_phase_q_companions",side_effect=companions):
            scheduler.tick(None)
        self.assertEqual(events,[
            ("power",200.0,208.0),
            ("counters",202.0,None),
        ])
        # If counters quarantine the RTU bus, deferred phase Q must not run.
        self.clock[0]=300.0
        scheduler.next_due=300.0
        scheduler.counter_next_due=300.0
        quiet=[False]
        def capture_fail(db,devices,*,heartbeat=None,counters=False,phase_q_deadline=None):
            if counters:
                quiet[0]=True
                return dict(layout="counters_v100",state="partial",attempted=1,saved=1,good=0)
            return dict(layout="wide_v100",state="complete",attempted=4,saved=4,good=4,
                        batch=batch,power_started={1:300.0,2:300.6})
        with patch.object(pc.persistent_rtu,"quarantined",side_effect=lambda *a:quiet[0]), \
             patch.object(pc,"capture_paired_snapshot",side_effect=capture_fail), \
             patch.object(pc,"capture_phase_q_companions") as comp2:
            scheduler.tick(None)
        comp2.assert_not_called()

    def test_phase_q_keeps_interval_budget_when_counter_is_in_future(self):
        scheduler=pw.FastPairedScheduler(10)
        scheduler.counter_next_due=104
        good=dict(layout="wide_v100",state="complete",attempted=4,saved=4,good=4)
        with patch.object(pc,"capture_paired_snapshot",return_value=good) as capture:
            scheduler.tick_power(None,independent=True)
            self.assertEqual(capture.call_args.kwargs["phase_q_deadline"],108)
            self.assertIsNone(scheduler._pending_phase_q)
            self.assertEqual(set(scheduler.power_credits),{1,2})

    def test_failed_power_prevents_counter_even_when_due(self):
        scheduler=pw.FastPairedScheduler(10)
        good=dict(layout="wide_v100",state="complete",attempted=4,saved=4,good=4)
        counter=dict(layout="counters_v100",state="complete",attempted=2,saved=2,good=2)
        bad=dict(layout="wide_v100",state="partial",attempted=2,saved=2,good=1)
        with patch.object(pc,"capture_paired_snapshot",side_effect=[good,counter,bad]) as capture:
            scheduler.tick(None)
            self.clock[0]=130
            scheduler.tick(None)
            self.clock[0]=131
            scheduler.tick(None)
            self.assertEqual(capture.call_count,3)
            self.assertIsNone(scheduler.power_credit(1))

    def test_config_change_invalidates_credit(self):
        scheduler=pw.FastPairedScheduler(10)
        scheduler.next_due=110
        scheduler.power_credits={i[0]:(i,110) for i in pc.pair_identity(self.devices)}
        changed=[dict(d,gateway_port=50007) for d in self.devices]
        with patch.object(pw,"ready_devices",return_value=changed), \
             patch.object(pc,"capture_paired_snapshot") as capture:
            scheduler.tick(None)
            capture.assert_not_called()

    def test_legacy_coupled_clock_unchanged(self):
        scheduler=pw.FastPairedScheduler(10)
        good=dict(layout="wide_v100",state="complete",attempted=4,saved=4,good=4)
        counter=dict(layout="counters_v100",state="complete",attempted=2,saved=2,good=2)
        with patch.dict(os.environ,{"RAKURS_INDEPENDENT_COUNTER_CLOCK_APPROVED":"NO"}), \
             patch.object(pc,"capture_paired_snapshot",side_effect=[good,counter,good]) as capture:
            scheduler.tick(None)
            self.clock[0]=121
            scheduler.tick(None)
            self.clock[0]=130
            scheduler.tick(None)
            self.assertEqual(capture.call_count,3)
            self.assertEqual(scheduler.counter_next_due,130)

    def test_background_alternates_only_commissioned_pair(self):
        self.assertEqual([d["id"] for d in pw.scheduled_background_order(self.devices,0)],[1,2])
        self.assertEqual([d["id"] for d in pw.scheduled_background_order(self.devices,1)],[2,1])
        self.assertEqual(pw.scheduled_background_order(self.devices[:1],1),self.devices[:1])
        with patch.dict(os.environ,{"RAKURS_ALTERNATE_BACKGROUND_APPROVED":"NO"}):
            self.assertEqual(pw.scheduled_background_order(self.devices,1),self.devices)

if __name__=="__main__":
    unittest.main(verbosity=2)
