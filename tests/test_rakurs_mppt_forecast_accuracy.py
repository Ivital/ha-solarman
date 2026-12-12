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
    def test_historical_resource_matching_not_forecast(self):
        from standalone import mppt_historical_validation as hv
        from standalone import pv_topology_forecast as tf
        config={"topology":{"orientation_state":"provisional"},"profile":{},"latitude":47.9,"longitude":33.35}
        def loader(top,profile,site,lo,hi):
            return {"state":"available","resource_basis":"historical_resource_estimate","method":tf.MODEL,
                    "hours":[{"start_utc":pf.iso(lo),"end_utc":pf.iso(lo+3600),"state":"available",
                              "trackers":[dict(t,estimated_kwh=v) for t,v in zip(self.tr,[2,0,2])]}]}
        result=hv.historical_assessment(config,[self.report()],self.expected,self.start+25*3600,loader=loader)
        self.assertEqual(result["matched_hours"],1)
        self.assertTrue(result["not_a_forecast"])
        self.assertFalse(result["calibration_applied"])
        self.assertAlmostEqual(result["measurement_groups"][0]["site"]["mae_kwh"],1)
        self.assertEqual(result["measurement_groups"][0]["trackers"][0]["shadow_validation"]["state"],"insufficient_sample")
        result=hv.historical_assessment(config,[self.report()],self.expected,self.start+25*3600,
                                       loader=lambda *args:{"state":"unavailable"})
        self.assertEqual(result["matched_hours"],0)
        self.assertEqual(result["resource_unavailable_days"],[self.day.isoformat()])
    def test_shadow_factor_chronological_holdout_and_no_promotion(self):
        from standalone import mppt_historical_validation as hv
        rows=[(self.start+d*86400+h*3600,0.8,1.0) for d in range(10) for h in range(10,14)]
        r=hv.shadow_candidate(rows,5.28)
        self.assertEqual(r["state"],"shadow_candidate_validated")
        self.assertAlmostEqual(r["factor"],0.8)
        self.assertFalse(r["applied"])
        self.assertEqual(r["training_days"],7)
        self.assertEqual(r["validation_days"],3)
        self.assertEqual(r["training_hours"],28)
        self.assertEqual(r["validation_hours"],12)
        reversed_holdout=[(s,1.1 if s>=self.start+7*86400 else a,p) for s,a,p in rows]
        self.assertEqual(hv.shadow_candidate(reversed_holdout,5.28)["state"],"independent_validation_not_improved")
        self.assertEqual(hv.shadow_candidate(rows[:28],5.28)["state"],"insufficient_sample")
if __name__=="__main__":unittest.main()
