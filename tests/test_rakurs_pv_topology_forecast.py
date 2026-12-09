"""Topology-aware hourly PV projection contract."""
import copy
import json
from pathlib import Path
import sys
import unittest
from datetime import datetime,timezone

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone import pv_profile as pv
from standalone import pv_topology_forecast as f

class TopologyForecastTests(unittest.TestCase):
    def setUp(self):
        self.top=json.loads((ROOT/"deploy/rakurs/standalone/pv_topology.example.json").read_text())
        self.profile=pv.default_profile()
        self.t=int(datetime(2026,6,21,10,tzinfo=timezone.utc).timestamp())
        self.row={"stamp":self.t,"ghi_wh_m2":700.,"bhi_wh_m2":500.,"dhi_wh_m2":200.,"bni_wh_m2":650.,"temperature_c":25.}
    def run_model(self,rows,hi=None):
        return f.model(self.top,self.profile,47.9,33.35,rows,self.t,hi or self.t+3600)
    def test_physical_mapping_and_95_degree_plane(self):
        r=self.run_model([self.row])
        h=r["hours"][0]
        self.assertEqual(r["total_kwp"],23.76)
        self.assertEqual(r["gamma_per_c"],-.0026)
        self.assertEqual(r["orientation_state"],"provisional")
        self.assertEqual([(t["slot"],t["mppt"],t["kwp"]) for t in h["trackers"]],[(1,1,5.28),(1,2,5.28),(2,1,13.2)])
        p={x["plane"]:x for x in h["planes"]}
        self.assertGreater(p[2]["poa_wh_m2"],0)
        self.assertNotEqual(p[1]["poa_wh_m2"],p[2]["poa_wh_m2"])
        self.assertAlmostEqual(h["inverters"][0]["estimated_kwh"],5.28*(p[1]["specific_kwh_kwp"]+p[2]["specific_kwh_kwp"]))
        self.assertAlmostEqual(h["inverters"][1]["estimated_kwh"],13.2*p[1]["specific_kwh_kwp"])
        self.assertAlmostEqual(h["estimated_kwh"],sum(x["estimated_kwh"] for x in p.values()))
        self.assertAlmostEqual(h["estimated_kwh"],sum(x["estimated_kwh"] for x in h["trackers"]))
    def test_missing_not_zero_and_partial_coverage(self):
        r=self.run_model([self.row],self.t+7200)
        self.assertEqual(r["common_hours"],1)
        self.assertFalse(r["complete"])
        self.assertIsNone(r["hours"][1]["estimated_kwh"])
        for key in ("temperature_c","bni_wh_m2"):
            row=dict(self.row);del row[key]
            r=self.run_model([row])
            self.assertIsNone(r["estimated_kwh"])
            self.assertTrue(all(t["estimated_kwh"] is None for t in r["hours"][0]["trackers"]))
    def test_zero_and_invalid_resource(self):
        zero=dict(self.row,ghi_wh_m2=0,bhi_wh_m2=0,dhi_wh_m2=0,bni_wh_m2=0)
        self.assertEqual(self.run_model([zero])["estimated_kwh"],0)
        for row in (dict(self.row,ghi_wh_m2=20),dict(self.row,bni_wh_m2=float("nan")),dict(self.row,temperature_c=True)):
            self.assertEqual(self.run_model([row])["state"],"unavailable")
        with self.assertRaises(ValueError):self.run_model([self.row,self.row])
    def test_thermal_and_legacy_geometry_independence(self):
        cool=self.run_model([dict(self.row,temperature_c=0)])["estimated_kwh"]
        hot=self.run_model([dict(self.row,temperature_c=40)])["estimated_kwh"]
        self.assertGreater(cool,hot)
        before=self.run_model([self.row])["estimated_kwh"]
        self.profile["gamma_per_c"]=-.01
        self.profile["arrays"][0]["tilt"]=5
        self.assertEqual(before,self.run_model([self.row])["estimated_kwh"])

if __name__=="__main__":unittest.main()
