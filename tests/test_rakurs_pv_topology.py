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
        self.assertEqual(r["trackers"][3]["plane"],None)
        self.assertEqual(r["orientation_state"],"provisional")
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
            self.assertEqual(params["arrays"][1]["tilt"],95)

    def test_optional_inventory(self):
        with patch.object(pv,"load",return_value=None),patch.object(pv,"load_scenario",return_value=None),patch.object(pv,"load_topology",return_value=None):
            self.assertNotIn("topology",pv.public_profile())
        with patch.object(pv,"load",return_value=None),patch.object(pv,"load_scenario",return_value=None),patch.object(pv,"load_topology",side_effect=ValueError):
            self.assertEqual(pv.public_profile()["topology"],{"state":"configuration_error"})

if __name__=="__main__":unittest.main()
