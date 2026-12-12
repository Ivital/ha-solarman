"""MPPT forecast history: causal publication and exact common-hour matching."""
import sys
import unittest
from pathlib import Path
from datetime import datetime,timezone,date
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone import pv_forecast as pf
from standalone import mppt_forecast_accuracy as a
from standalone import mppt_rollup as m
from decimal import Decimal as D
from datetime import timedelta

class MPPTForecastAccuracyTests(unittest.TestCase):
    def setUp(self):
        self.day=date(2026,12,11)
        self.lo=m.utc_midnight(self.day)
        self.start=int(self.lo.replace(tzinfo=timezone.utc).timestamp())
        self.now=self.start+7200
        self.expected={(1,1):5.28,(1,2):5.28,(2,1):13.2}
        self.tr=[{"slot":s,"mppt":p,"kwp":k} for (s,p),k in self.expected.items()]
        self.issue=self.start-4*3600
        self.cycle=self.issue//21600*21600
    def snap(self,start,values,issued=None):
        return {"issued_at":self.issue if issued is None else issued,"model_cycle":self.cycle,"rows":[],
                "mppt_rows":[[s,p,start,k,v] for ((s,p),k),v in zip(self.expected.items(),values)]}
    def report(self):
        pts=lambda v:[(self.lo+timedelta(minutes=i),D(v)) for i in range(61)]
        return m.report(self.day,self.lo+timedelta(hours=1),self.tr,
                        {k:pts(v) for k,v in zip(self.expected,["1","0","2"])},"a"*64)
    def test_snapshot_preserves_zero_and_old_rows(self):
        h={"start_utc":pf.iso(self.start),"trackers":[dict(t,estimated_kwh=v) for t,v in zip(self.tr,[1,0,None])]}
        result={"provider":"NOAA GFS","model_basis":"physical_topology","arrays":[{"slot":1,"hours":[{"start_utc":h["start_utc"],"kw":1}]}],"hours":[h]}
        snap=pf.forecast_snapshot(result,self.issue)
        self.assertEqual(snap["rows"],[[1,self.start,1]])
        self.assertEqual(snap["mppt_rows"],[[1,1,self.start,5.28,1],[1,2,self.start,5.28,0]])
        self.assertNotIn("mppt_rows",pf.forecast_snapshot(dict(result,provider="Open-Meteo"),self.issue))
    def test_exact_common_and_metrics(self):
        r=a.evaluate([self.snap(self.start,[2,0,2])],[self.report()],self.expected,self.now)
        self.assertEqual(r["matched_hours"],1)
        group=r["measurement_groups"][0]
        self.assertAlmostEqual(group["site"]["mae_kwh"],1)
        self.assertEqual(group["trackers"][1]["actual_kwh"],0)
        self.assertIsNone(group["trackers"][1]["wape_pct"])
        self.assertFalse(r["calibration_applied"])
    def test_reject_legacy_late_partial_wrong_capacity(self):
        good=self.snap(self.start,[1,0,2])
        late=self.snap(self.start,[9,0,2],self.start-2*3600)
        partial=self.snap(self.start,[1,0])
        wrong=self.snap(self.start,[1,0,2]);wrong["mppt_rows"][0][3]=99
        legacy={"issued_at":self.issue,"rows":[[1,self.start,1]]}
        self.assertEqual(a.predictions([late,partial,wrong,legacy],self.expected,self.now),{})
        self.assertEqual(a.predictions([good,late],self.expected,self.now)[self.start]["values"][(1,1)],1)
        r=self.report();r["hours"][0]["common_kwh"]=None
        self.assertEqual(a.evaluate([good],[r],self.expected,self.now)["matched_hours"],0)
if __name__=="__main__":unittest.main()
