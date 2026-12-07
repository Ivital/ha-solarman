"""Scope comparisons must use the same complete hour, with no implicit zeros."""
import sys
import unittest
from pathlib import Path
from decimal import Decimal as D
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.ops.audit_v106_counter_scope import compare_hour

class ScopeTests(unittest.TestCase):
    def test_branch_sum_is_not_assumed_net(self):
        readings={(1,"grid_import_total"):{"state":"estimated","value":D("3")},
                  (2,"grid_import_total"):{"state":"estimated","value":D("2")}}
        power={"covered_seconds":D(3600),"branches":{"1":{"grid":{"positive_kwh":D(3)}},"2":{"grid":{"positive_kwh":D(2)}}},"net":{"grid":{"positive_kwh":D(4)}}}
        r=compare_hour(readings,power)["grid_import_total"]
        self.assertEqual(r["errors"]["sum_gross"],D(0))
        self.assertEqual(r["errors"]["sum_net"],D(1))
        self.assertEqual(r["errors"]["slot1_site"],D(1))
        power["covered_seconds"]=D(3599)
        self.assertEqual(compare_hour(readings,power),{})
        power["covered_seconds"]=D(3600)
        readings[2,"grid_import_total"]["state"]="partial"
        self.assertEqual(compare_hour(readings,power),{})

    def test_zero_is_valid(self):
        readings={(i,"grid_export_total"):{"state":"exact","value":D(0)} for i in (1,2)}
        power={"covered_seconds":D(3600),"branches":{str(i):{"grid":{"negative_kwh":D(0)}} for i in (1,2)},"net":{"grid":{"negative_kwh":D(0)}}}
        self.assertEqual(compare_hour(readings,power)["grid_export_total"]["errors"]["sum_net"],D(0))
