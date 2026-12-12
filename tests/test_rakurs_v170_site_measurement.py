"""Consolidated V170 contract: separate boundaries, inventory and solar scenario."""
from datetime import datetime
from decimal import Decimal as D
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone import site_measurement as sm
from standalone import pv_profile as pv
from standalone import solar_resource as sr

T=datetime(2026,12,10)
def row(value,unit="W",frame=10):
    return {"value":D(str(value)),"unit":unit,"frame_id":frame,"observed_at_utc":T}
class SiteMeasurementTests(unittest.TestCase):
    def setUp(self):
        self.topology=json.loads((ROOT/"deploy/rakurs/standalone/pv_topology.example.json").read_text())
    def test_grid_directions_not_hidden_by_zero_total(self):
        fields={k:row(v) for k,v in zip(("p3_0181","p3_0182","p3_0183","p3_0184"),(100,100,-200,0))}
        r=sm.phase_report(fields,"grid")
        self.assertTrue(r["same_frame"])
        self.assertTrue(r["simultaneous_opposite_directions"])
        self.assertEqual(r["phase_sum_w"],0)
        self.assertEqual(r["phase_residual_w"],0)
        self.assertFalse(r["sign_verified"])
        fields["p3_0183"]["frame_id"]=11
        self.assertIsNone(sm.phase_report(fields,"grid")["phase_sum_w"])
        del fields["p3_0184"]
        self.assertIsNone(sm.phase_report(fields,"grid")["total"])
    def test_separate_ct_output_and_ups_no_fallback(self):
        fields={"p3_0179":row(100),"p3_0194":row(200),"p3_0200":row(300)}
        self.assertEqual(sm.phase_report(fields,"external_ct")["total"]["value"],100)
        self.assertEqual(sm.phase_report(fields,"output")["total"]["value"],200)
        self.assertEqual(sm.phase_report(fields,"ups")["total"]["value"],300)
        self.assertIsNone(sm.phase_report(fields,"load_consumption")["total"])
    def test_night_trackers_stay_connected_and_unconnected_omitted(self):
        fields={k:row(v,u) for k,v,u in (("p3_0221",0,"W"),("p3_0225",300,"V"),("p3_0226",0,"A"),
                                          ("p3_0162",230,"V"),("p3_0163",230,"V"),("p3_0164",230,"V"),("p3_0169",50,"Hz"))}
        batch={"state":"available","wire_verified":True,"devices":[{"device_id":1,"fields":fields},{"device_id":2,"fields":{}}]}
        r=sm.build(batch,self.topology)
        self.assertEqual([(t["slot"],t["mppt"]) for t in r["trackers"]],[(1,1),(1,2),(2,1)])
        self.assertEqual(r["trackers"][0]["p_minus_ui_w"],0)
        self.assertEqual(r["trackers"][0]["specific_w_per_kwp"],0)
        self.assertIsNone(r["trackers"][1]["power"])
        self.assertEqual(r["devices"][0]["grid_voltage_state"],"voltage_present")
        self.assertIsNone(r["bms"]["soh"])
        self.assertEqual(sm.build({"state":"incomplete_batch"},self.topology)["state"],"unavailable")
    def test_power_mapping_and_profile_defaults(self):
        self.assertEqual(sm.PV_FIELDS[2],("p3_0222","p3_0227","p3_0228"))
        with patch.object(pv,"load",return_value=pv.default_profile()),patch.object(pv,"load_topology",return_value=self.topology):
            a=pv.arguments({"basis":"geometry_plane"})
            self.assertEqual((a["kwp1"],a["kwp2"],a["gamma"],a["thermal"]),(18.48,5.28,-.0026,"1"))
            self.assertIsNone(pv.arguments({})["kwp1"])
            self.assertEqual(pv.arguments({"basis":"geometry_plane","kwp1":"20"})["kwp1"],"20")
        params=sr.optimization_parameters(a)
        self.assertEqual(params["arrays"][1]["tilt"],95)
        self.assertIn(95,params["candidate_tilts"])
        self.assertFalse(params["mechanical_range_verified"])
        self.assertNotIn("candidate_tilts",sr.optimization_parameters({}))
    def test_95_degree_candidate_and_capacity_weighted_strategies(self):
        grid=[{0:1.,90:2.,95:3.} for _ in range(12)]
        p=sr.cyclic_tilt_schedule(grid,0,candidate_tilts=(0,90,95))
        self.assertEqual(p["tilts"],[95]*12)
        p["max_changes"]=0
        arrays=[{"slot":1,"baseline":{"specific_kwh_kwp":24.}},
                {"slot":2,"baseline":{"specific_kwh_kwp":24.}}]
        params={"arrays":[{"slot":1,"kwp":18.48},{"slot":2,"kwp":5.28}]}
        r=sr.site_strategy_summary(params,[{"slot":i,"plans":[p]} for i in (1,2)],arrays)
        self.assertAlmostEqual(r["baseline_kwh"],24*23.76)
        self.assertAlmostEqual(r["plans"][0]["scenario_kwh"],36*23.76)
        self.assertEqual(r["plans"][0]["gain_pct"],50)
        self.assertEqual(r["limit_scope"],"per_plane")
    def test_canonical_contract_not_commissioning(self):
        c=sm.source_contract()
        self.assertEqual(c["grid_power"]["aggregation"],"native_or_master_ct_separate")
        self.assertEqual(c["generator_energy_total"]["aggregation"],"master_and_branch_sum_separate")
        self.assertTrue(all(v["fallback"]=="none" and not v["physical_boundary_verified"] for v in c.values()))
    def test_integrated_canonical_source_and_signed_phases(self):
        fields={k:row(v) for k,v in zip(("p3_0176","p3_0177","p3_0178","p3_0179"),(100,100,-200,0))}
        r=sm.phase_report(fields,"external_ct")
        self.assertEqual((r["phase_positive_w"],r["phase_negative_magnitude_w"]),(200,200))
        self.assertEqual(sm.source_contract()["external_ct_phase_reports"]["source_slots"],[1])
        self.assertEqual(sm.source_contract()["bms_charge_limit"]["source_slots"],[1])
        fields["p3_0178"]["frame_id"]=11
        self.assertIsNone(sm.phase_report(fields,"external_ct")["phase_positive_w"])
        self.assertEqual(sm.voltage_observation([row(0,"V")]*3),"all_phases_near_zero")
        self.assertEqual(sm.voltage_observation([row(0,"V"),None,row(0,"V")]),"unknown")
        self.assertEqual(sm.voltage_observation([row(230,"V"),row(0,"V"),row(230,"V")]),"mixed_or_low_voltage")
    def test_integrated_mppt_reconciliation_and_bms_zero_limit(self):
        fields={"p3_0220":row(400),"p3_0221":row(100),"p3_0222":row(200),
                "p3_0118":row(54,"V"),"p3_0115":row(0,"A"),"p3_0116":row(50,"A")}
        batch={"state":"available","wire_verified":True,"devices":[{"device_id":1,"fields":fields},{"device_id":2,"fields":{}}]}
        r=sm.build(batch,self.topology)
        self.assertEqual(r["pv_reconciliation"][0]["reported_minus_mppt_sum_w"],100)
        self.assertEqual(r["pv_reconciliation"][0]["mppt_sum_w"],300)
        self.assertIsNone(r["pv_reconciliation"][1]["mppt_sum_w"])
        self.assertEqual(r["bms"]["limits"]["charge"]["reported_limit_kw"],0)
        self.assertEqual(r["bms"]["limits"]["discharge"]["reported_limit_kw"],D("2.7"))
        fields["p3_0115"]["frame_id"]=11
        self.assertIsNone(sm.bms_limits(fields)["charge"]["reported_limit_kw"])
if __name__=="__main__":unittest.main()
