"""Daily installed MPPT screening. No device or database access."""
import sys
import unittest
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import app as m
from manual_rakurs_v173_pv_screen import verify


class PvScreen(unittest.TestCase):
    def setUp(self):
        self.lo=datetime(2026,12,13,10)
        self.hi=self.lo+timedelta(hours=1)
        self.devices=[dict(id=s,device_key=f"D{s}",slot_no=s) for s in (1,2)]
        self.topology=dict(state="configured",inverters=[dict(slot=s,kwp=5) for s in (1,2)],
            trackers=[dict(slot=s,mppt=n,strings=int((s,n)!=(2,2))) for s in (1,2) for n in (1,2)])
        self.profile=dict(date="2026-12-13",period="day",sources={},buckets=[dict(start=self.lo,end=self.hi,
                          label="12:00",local_key="12:00+02:00",channels={})])
        self.rows=[]

    def sample(self,slot,key,value,unit="кВт",us=0):
        self.rows.append(dict(t=self.lo+timedelta(microseconds=us),device_id=slot,signal_key=key,v=value,unit=unit))

    def add(self,s,n,p,v,i,us=0):
        for k,value,unit in [("power",p,"кВт"),("voltage",v,"В"),("current",i,"А")]:
            self.sample(s,f"pv{n}_{k}",value,unit,us)

    def report(self,cutoff=None):
        ctx=m.anomaly_diagnostic_context(self.topology,{},cutoff or self.hi)
        return m.anomaly_report(self.profile,self.devices,self.rows,[],aligned=True,context=ctx)

    def test_installed_sum_and_independent_check(self):
        self.add(1,1,"6",300,10)
        self.add(1,2,"3",300,10)
        self.sample(1,"pv_power",9)
        self.add(2,1,"3",300,10)
        self.sample(2,"pv_power",3)
        self.add(2,2,"5",500,0) # disconnected yet reporting a value
        self.add(2,1,"3",300,10,1)
        self.sample(2,"pv_power",4,us=1) # no inactive row, still compare
        r=self.report()
        self.assertEqual(r["evaluated"]["pv_sum_residual"],3)
        self.assertEqual(r["evaluated"]["mppt_power_residual"],4)
        self.assertEqual([(e["rule"],e["slot"],e["count"]) for e in r["events"]],
                         [("mppt_power_residual",1,1),("pv_sum_residual",2,1)])
        checked=verify(m.serialize(r))
        self.assertEqual(checked["trackers"][0]["peak"]["rounding_gap_w"],"2983.9975")
        self.assertEqual(checked["pv_sums"][1]["over_threshold"],1)

    def test_zero_attribution_rounding_and_threshold(self):
        for i,(p,u,a) in enumerate([(0,300,0),(".015",300,0),(".016",300,0),
                                     (0,300,".1"),(".200",300,0),(".201",300,0),(".0015",300,0)]):
            self.add(2,1,p,u,a,i)
        r=self.report()
        t=r["pv_context"]["mppt_screen"]["trackers"][2]
        self.assertEqual((t["complete"],t["zero_power"],t["zero_current"]),(7,2,6))
        self.assertEqual((t["zero_current_positive_power"],t["zero_power_positive_current"]),(5,1))
        self.assertEqual((t["outside_rounding"],t["off_grid"],t["screened"],t["over_threshold"]),(4,1,2,1))
        self.assertEqual(r["events"][0]["value"],D(".201"))

    def test_partial_conflict_unknown_and_limit(self):
        self.add(1,1,3,300,10)
        self.sample(1,"pv1_current",11,"А")
        self.sample(1,"pv1_current",10,"А",1)
        self.sample(1,"pv_power",3)
        self.add(1,2,4,400,10,2)
        r=self.report(self.lo+timedelta(microseconds=1))
        stats=r["pv_context"]["mppt_screen"]
        self.assertEqual(stats["trackers"][0]["partial"],2)
        self.assertEqual(stats["pv_sums"][0]["incomplete"],1)
        self.assertNotIn("pv_sum_residual",r["evaluated"])
        self.assertNotIn("mppt_power_residual",r["evaluated"])
        self.topology["trackers"].append(self.topology["trackers"][0])
        r=self.report()
        self.assertFalse(r["pv_context"]["configured"])
        self.assertEqual(r["pv_context"]["mppt_screen"]["trackers"],[])
        self.assertIn("pv_sum_residual",r["not_evaluated_reasons"])
        self.rows=None
        self.assertEqual(self.report()["sample_state"],"sample_limit")

    def test_steps_match_commissioning_profile(self):
        from standalone.commission_decoder_core import DEFINITIONS
        keys={f"pv{n}_{name}":scale for n in (1,2) for name,scale in
              (("power",D(1)),("voltage",D(".1")),("current",D(".1")))}
        self.assertEqual({f["signal_key"]:D(f["rule"]["scale"]) for f in DEFINITIONS
                          if f.get("signal_key") in keys},keys)
