"""V152: physical PV inventory must not alias geometric plane IDs."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone import pv_profile as pv
from standalone import solar_resource as sr

class PVTopologyTests(unittest.TestCase):
    def setUp(self):
        self.raw=json.loads((ROOT/"deploy/rakurs/standalone/pv_topology.example.json").read_text())

    def test_inventory_and_geometry_are_distinct(self):
        r=pv.topology_summary(self.raw)
        self.assertEqual((r["total_panels"],r["total_strings"],r["total_kwp"]),(36,4,23.76))
        self.assertEqual([a["kwp"] for a in r["inverters"]],[10.56,13.2])
        self.assertEqual([p["kwp"] for p in r["planes"]],[18.48,5.28])
        self.assertEqual([t["kwp"] for t in r["trackers"]],[5.28,5.28,13.2,0])
        self.assertEqual(r["trackers"][2]["impp_a"],29.36)
        self.assertEqual([s["id"] for s in r["physical_strings"]],["d1-mppt1-s1","d1-mppt2-s1","d2-mppt1-s1","d2-mppt1-s2"])
        self.assertEqual([s["panels"] for s in r["physical_strings"]],[8,8,10,10])
        self.assertTrue(all(s["telemetry_scope"]=="mppt_aggregate" for s in r["physical_strings"]))
        self.assertEqual(r["trackers"][3]["plane"],None)
        self.assertEqual(r["orientation_state"],"provisional")
        self.assertEqual([(p["plane"],p["tilt"],p["azimuth"]) for p in r["planes"]],[(1,51,198),(2,95,108)])
        self.assertEqual(r["planes"][0]["trackers"],[{"slot":1,"mppt":1},{"slot":2,"mppt":1}])

    def test_bad_records_rejected(self):
        for patch_values in ({"strings":3},{"strings":True},{"mppt":2},{"panels_per_string":0},{"plane":None}):
            r=copy.deepcopy(self.raw)
            r["trackers"][0].update(patch_values)
            with self.assertRaises(ValueError):pv.validate_topology(r)
        r=copy.deepcopy(self.raw)
        r["trackers"][3]["plane"]=1
        with self.assertRaises(ValueError):pv.validate_topology(r)
        r=copy.deepcopy(self.raw)
        r["orientation_state"]="guaranteed"
        with self.assertRaises(ValueError):pv.validate_topology(r)

    def test_scenario_and_legacy_profile(self):
        profile=pv.default_profile()
        estimate=pv.validate_scenario({"version":1,"arrays":[{"slot":1,"panel_count":28,"module_wp":700},{"slot":2,"panel_count":8,"module_wp":700}]})
        with patch.object(pv,"load",return_value=profile),patch.object(pv,"load_scenario",return_value=estimate),patch.object(pv,"load_topology",return_value=self.raw):
            result=pv.public_profile()
            self.assertTrue(result["legacy_scenario_conflict"])
            self.assertIsNone(result["parameters"]["kwp1"])
            scenario=result["geometry_scenario"]
            self.assertEqual(scenario["basis"],"geometry_plane")
            self.assertEqual(scenario["orientation_state"],"provisional")
            self.assertEqual(scenario["parameters"]["gamma"],-.0026)
            self.assertEqual(scenario["parameters"]["kwp1"],18.48)
            self.assertEqual(scenario["parameters"]["kwp2"],5.28)
            params=sr.optimization_parameters({**scenario["parameters"],"thermal":"1"})
            self.assertEqual([a["kwp"] for a in params["arrays"]],[18.48,5.28])
            self.assertIsNone(params["arrays"][0]["ac_kw"])
            self.assertEqual([(a["tilt"],a["azimuth"]) for a in params["arrays"]],[(51,198),(95,108)])

    def test_geometry_mapping_preserves_energy_and_physical_capacity(self):
        scenario=pv.geometry_scenario(self.raw,pv.default_profile())
        params=sr.optimization_parameters({**scenario["parameters"],"thermal":"0"})
        values={1:{"poa_wh_m2":800,"specific_kwh_kwp":.8},2:{"poa_wh_m2":300,"specific_kwh_kwp":.3}}
        physical,potential=pv.inverter_potential(self.raw,params,{1:values,2:{1:values[1]}})
        self.assertEqual([a["kwp"] for a in physical["arrays"]],[10.56,13.2])
        self.assertAlmostEqual(potential[1][1]["scenario_kwh"],5.28*.8+5.28*.3)
        self.assertAlmostEqual(potential[1][2]["scenario_kwh"],13.2*.8)
        self.assertAlmostEqual(potential[1][1]["poa_wh_m2"],550)
        self.assertNotIn(1,potential[2])
        self.assertIn(2,potential[2])
        params["arrays"][0]["kwp"]=19.6
        with self.assertRaises(ValueError):pv.inverter_potential(self.raw,params,{})
        params["arrays"][0]["kwp"]=18.48
        params["arrays"][0]["ac_kw"]=20
        with self.assertRaises(ValueError):pv.inverter_potential(self.raw,params,{})

    def test_optional_inventory(self):
        with patch.object(pv,"load",return_value=None),patch.object(pv,"load_scenario",return_value=None),patch.object(pv,"load_topology",return_value=None):
            self.assertNotIn("topology",pv.public_profile())
        with patch.object(pv,"load",return_value=None),patch.object(pv,"load_scenario",return_value=None),patch.object(pv,"load_topology",side_effect=ValueError):
            self.assertEqual(pv.public_profile()["topology"],{"state":"configuration_error"})

if __name__=="__main__":unittest.main()
