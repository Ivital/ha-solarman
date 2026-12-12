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
    def test_operating_context_grouping_does_not_confirm_curtailment(self):
        from standalone import mppt_operating_context as oc
        a={self.start:{"values":{(1,1):1}},self.start+3600:{"values":{(1,1):2}}}
        p={s:{(1,1):4} for s in a}
        flow={"state":"near_zero_ct_and_idle_battery","site_signature":"b"*64,
              **{k:0.0 for k in ("site_pv_kwh","office_kwh","battery_charge_kwh","battery_discharge_kwh","grid_import_kwh","grid_export_kwh","generator_import_kwh","generator_export_kwh")}}
        r=oc.describe(sorted(a),a,p,{self.start:flow},5.28)
        self.assertEqual(r["counts"],{"near_zero_ct_and_idle_battery":1,"missing_full_site_context":1})
        self.assertEqual(r["groups"][0]["model_minus_actual_kwh"],3)
        self.assertIsNone(r["groups"][1]["office_kwh"])
        self.assertFalse(r["curtailment_verified"])
        self.assertEqual(r["physical_calibration_eligible_hours"],0)
    def test_operating_context_requires_complete_utc5_and_bracket(self):
        from standalone import mppt_operating_context as oc
        from unittest.mock import patch
        def channels(grid):
            return {k:{"positive_kwh":D("0"),"negative_kwh":D("0"),"covered_min_kw":v,"covered_max_kw":v}
                    for k,v in (("pv",D(1)),("load",D(1)),("battery",D(0)),("grid",grid),("generator",D(0)))}
        bs=[{"start":self.lo+timedelta(minutes=5*i),"end":self.lo+timedelta(minutes=5*(i+1)),
             "state":"full","channels":channels(D("0.5"))} for i in range(12)]
        row={"history_buckets":True,"source_signature":"c"*64,"source_cutoff_utc":pf.iso(self.start+3720)}
        with patch.object(oc,"decode",return_value={"master_external_ct":bs}):
            self.assertEqual(oc.hourly_context([row])[self.start]["state"],"continuous_grid_import_observed")
            row["source_cutoff_utc"]=pf.iso(self.start+3600)
            self.assertEqual(oc.hourly_context([row]),{})
            row["source_cutoff_utc"]=pf.iso(self.start+3720)
            bs[2]["state"]="partial"
            self.assertEqual(oc.hourly_context([row]),{})
            bs[2]["state"]="full"
            for b in bs:b["channels"]=channels(D("0"))
            self.assertEqual(oc.hourly_context([row])[self.start]["state"],"near_zero_ct_and_idle_battery")
    def test_field_evidence_complete_span_and_invalid_barriers(self):
        from standalone import mppt_field_evidence as fe
        hi=self.lo+timedelta(hours=1)
        rs=[{"t":self.lo+timedelta(minutes=i),"v":D("70"),"label":None} for i in range(61)]
        r=fe.summarize("bms_soc",rs,self.lo,hi)
        self.assertEqual(r["state"],"complete_report")
        self.assertEqual(r["minimum"],70)
        self.assertEqual(fe.summarize("bms_soc",rs[1:],self.lo,hi)["state"],"missing")
        self.assertEqual(fe.summarize("bms_soc",rs[:20]+rs[23:],self.lo,hi)["state"],"gap")
        rs[20]["v"]=None
        self.assertEqual(fe.summarize("bms_soc",rs,self.lo,hi)["state"],"invalid")
        rs[20]["v"]=D("101")
        self.assertEqual(fe.summarize("bms_soc",rs,self.lo,hi)["state"],"invalid")
        for r in rs:r.update(v=None,label="Zero Export To CT")
        r=fe.summarize("work_mode",rs,self.lo,hi)
        self.assertEqual(r["constant_report"],{"representation":"text","value":"Zero Export To CT"})
        rs[20]["label"]="other"
        self.assertEqual(fe.summarize("work_mode",rs,self.lo,hi)["state"],"complete_report_changed")
    def test_field_evidence_bounded_latest_hours_and_unknown_bindings(self):
        from standalone import mppt_field_evidence as fe
        from unittest.mock import patch
        with patch.object(fe,"bindings",return_value={}):
            starts=[self.start+i*3600 for i in range(8)]
            r=fe.read_hours(None,[],starts,self.lo+timedelta(days=1))
        self.assertEqual(r["candidate_hours"],8)
        self.assertEqual(r["reported_hours"],5)
        self.assertEqual(r["complete_report_hours"],0)
        self.assertEqual(r["hours"][0]["fields"]["bms_soc"]["state"],"binding_unavailable")
        self.assertEqual(r["physical_calibration_eligible_hours"],0)
        self.assertFalse(r["curtailment_verified"])
    def test_constraint_screen_absent_grid_full_battery_and_missing_mode(self):
        from standalone import mppt_field_evidence as fe
        complete=lambda a,b:{"state":"complete_report","minimum":a,"maximum":b}
        fields={"bms_soc":complete(99,100),"bms_charge_limit":complete(0,10),"bms_voltage":complete(53.8,54.6),
                **{"grid_l"+str(i)+"_voltage":complete(0,0) for i in (1,2,3)},"work_mode":{"state":"missing"}}
        r=fe.risk_screen(fields,"near_zero_ct_with_battery_flow")
        self.assertEqual(r["state"],"island_high_soc_low_charge_acceptance")
        self.assertAlmostEqual(r["charge_limit_report_upper_bound_kw"],.546)
        self.assertFalse(r["curtailment_confirmed"])
        self.assertFalse(r["physical_calibration_eligible"])
        fields["bms_charge_limit"]=complete(0,61)
        self.assertEqual(fe.risk_screen(fields,"near_zero_ct_with_battery_flow")["state"],"high_soc_possible_charge_constraint")
        fields["bms_soc"]=complete(79,89)
        fields["bms_charge_limit"]=complete(125,152)
        self.assertEqual(fe.risk_screen(fields,"near_zero_ct_with_battery_flow")["state"],"island_operation_reported")
        fields["grid_l1_voltage"]={"state":"gap"}
        self.assertEqual(fe.risk_screen(fields,"near_zero_ct_with_battery_flow")["grid_voltage_state"],"unknown")
    def test_constraint_screen_exact_hour_missing_and_signed_residual(self):
        from standalone import mppt_field_evidence as fe
        t={"slot":1,"mppt":1,"kwp":5.28,"actual_kwh":3,"model_kwh":2}
        h={"start_utc":pf.iso(self.start),"site_flow_state":"other_or_mixed_flow","site_signature":"b"*64,"trackers":[t]}
        later={**h,"start_utc":pf.iso(self.start+3600)}
        r=fe.screen_comparison({"measurement_groups":[{"source_signature":"a"*64,"daylight_comparison_hours":[h,later]}],
                               "historical_operating_field_evidence":{"hours":[{"start_utc":h["start_utc"],"fields":{}}]}})
        self.assertEqual(r["daylight_hours"],2)
        self.assertEqual(r["counts"],{"insufficient_field_evidence":1,"field_evidence_not_read":1})
        self.assertEqual(r["groups"][0]["categories"][0]["model_minus_actual_kwh"],-1)
        self.assertEqual(r["physical_calibration_eligible_hours"],0)
if __name__=="__main__":unittest.main()
