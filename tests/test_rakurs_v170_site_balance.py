"""V170: full directional energy balance without implicit GEN/CT substitution."""
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import energy_common_window as w
from standalone import energy_integral_audit as audit
from standalone import paired_snapshot as ps

T=datetime(2026,12,10)
def at(s):
    return T+timedelta(seconds=s)

def stream(v,times=tuple(range(0,3601,60))):
    return [(at(t),D(v)) for t in times]

def fixture():
    return {(did,ch):stream(v) for did,ch,v in (
        (1,"pv",6),(2,"pv",3),(1,"load",2),(2,"load",4),
        (1,"battery",-3),(2,"battery",2),(1,"grid",1),(2,"grid",-1),
        (1,"generator",2),(2,"generator",99),(1,"external_ct",-2),
        (2,"external_ct",99))}

class SiteBalanceTests(unittest.TestCase):
    def test_native_and_master_ct_are_independent(self):
        r=w.site_report(fixture(),at(0),at(3600))
        native=r["scenarios"]["native_branch_sum"]
        ct=r["scenarios"]["master_external_ct"]
        for item in (native,ct):
            self.assertEqual(item["coverage_pct"],100)
            self.assertAlmostEqual(item["net"]["generator"]["positive_kwh"],D(2))
            self.assertAlmostEqual(item["net"]["battery"]["negative_kwh"],D(1))
            self.assertAlmostEqual(item["incoming_kwh"],D(11))
            self.assertTrue(item["generator_included"])
            self.assertFalse(item["aggregation_verified"])
            self.assertFalse(item["physical_loss_verified"])
            self.assertFalse(item["sign_verified"])
            self.assertNotIn("generator",item["branches"]["2"])
        self.assertAlmostEqual(native["outgoing_kwh"],D(7))
        self.assertAlmostEqual(native["balance_residual_kwh"],D(4))
        self.assertAlmostEqual(ct["outgoing_kwh"],D(9))
        self.assertAlmostEqual(ct["balance_residual_kwh"],D(2))
        self.assertNotIn("grid",ct["branches"]["2"])
        self.assertNotIn("external_ct",ct["branches"]["2"])
        self.assertAlmostEqual(ct["net"]["grid"]["negative_kwh"],D(2))
        self.assertEqual(ct["directional_cancellation"]["grid"]["cancelled_negative_kwh"],0)
        for item in (native,ct):
            self.assertEqual(len(item["hours"]),1)
            self.assertAlmostEqual(item["hours"][0]["balance_residual_kwh"],item["balance_residual_kwh"])

    def test_no_generator_is_not_zero(self):
        s=fixture()
        del s[1,"generator"]
        r=w.site_report(s,at(0),at(3600),include_hours=False)
        for item in r["scenarios"].values():
            self.assertEqual(item["state"],"unavailable")
            self.assertIsNone(item["net"])
            self.assertIsNone(item["incoming_kwh"])
            self.assertIsNone(item["balance_residual_kwh"])
        legacy=w.common_report(s,at(0),at(3600),include_hours=False)
        self.assertEqual(legacy["state"],"estimated")
        self.assertNotIn("generator",legacy["net"])

    def test_measured_zero_and_reverse_gen(self):
        s=fixture()
        s[1,"generator"]=stream(0)
        zero=w.estimate_window(s,at(0),at(3600),site_grid="native_branch_sum")
        self.assertAlmostEqual(zero["balance_residual_kwh"],D(2))
        s[1,"generator"]=stream(-2)
        reverse=w.estimate_window(s,at(0),at(3600),site_grid="native_branch_sum")
        self.assertAlmostEqual(reverse["net"]["generator"]["negative_kwh"],D(2))
        self.assertAlmostEqual(reverse["incoming_kwh"],D(9))
        self.assertAlmostEqual(reverse["outgoing_kwh"],D(9))
        self.assertAlmostEqual(reverse["balance_residual_kwh"],D(0))

    def test_missing_ct_never_substitutes_native(self):
        s=fixture()
        del s[1,"external_ct"]
        r=w.site_report(s,at(0),at(3600),include_hours=False)["scenarios"]
        self.assertEqual(r["native_branch_sum"]["state"],"estimated")
        self.assertEqual(r["master_external_ct"]["state"],"unavailable")
        s=fixture()
        del s[2,"grid"]
        r=w.site_report(s,at(0),at(3600),include_hours=False)["scenarios"]
        self.assertEqual(r["native_branch_sum"]["state"],"unavailable")
        self.assertEqual(r["master_external_ct"]["state"],"estimated")

    def test_generator_gap_excludes_same_time_for_all_channels(self):
        s=fixture()
        s[1,"generator"]=stream(2,(0,60,300,360))
        r=w.estimate_window(s,at(0),at(360),site_grid="native_branch_sum")
        self.assertEqual(r["covered_seconds"],120)
        self.assertEqual(r["excluded_seconds"],240)
        self.assertAlmostEqual(r["net"]["pv"]["positive_kwh"],D(9)/30)
        self.assertAlmostEqual(r["net"]["generator"]["positive_kwh"],D(2)/30)

    def test_shared_directional_arithmetic(self):
        r=ps.signed_power_balance(D(9),D(6),D(-1),D(-2),D(2))
        self.assertEqual(r["incoming"],11)
        self.assertEqual(r["outgoing"],9)
        self.assertEqual(r["residual"],2)
        with self.assertRaises(ValueError):
            ps.balance_flows(pv=D(-1),load=D(0),battery_discharge=D(0),
                battery_charge=D(0),grid_import=D(0),grid_export=D(0),
                generator_input=D(0),generator_reverse=D(0))

    def test_strict_archive_query_keeps_span_and_poll_contract(self):
        b=dict(device_id=1,field_id=1,mapping_revision="a"*64,signal_id=5,unit="W",
               start_address=664,word_count=4,rule_json="{}")
        q=MagicMock(return_value=[{"t":at(0),"v":D(2500)}])
        with patch("standalone.verified_decode.binding_span",return_value=4):
            self.assertEqual(audit.query_points(q,b,at(0),at(60),strict_span=True),
                             [(at(0),D("2.5"))])
        sql,params=q.call_args.args
        self.assertIn("p.status='complete'",sql)
        self.assertIn("p.request_count=p.response_count",sql)
        self.assertIn("p.exception_count=0",sql)
        self.assertIn("f.start_address<=%s",sql)
        self.assertIn("f.start_address+f.requested_count>=%s",sql)
        self.assertEqual(params[2:4],(664,668))
        self.assertEqual(params[-1],audit.MAX_ROWS+1)
        self.assertIn("CASE WHEN EXISTS",sql)
        self.assertIn("ELSE NULL END AS v",sql)

    def test_site_audit_caps_end_and_uses_strict_brackets(self):
        s=fixture()
        selected={k:dict(field_key=k[1],mapping_revision="a"*64) for k in s if k[0]==1 or k[1] not in ("external_ct","generator")}
        with patch.object(audit,"select_bindings",return_value=selected) as select, patch.object(audit,"query_common_points",side_effect=lambda q,b,*a,**kw: stream(0)) as read:
            r=audit.audit_site(None,[],at(0),at(3600),source_cutoff=at(1800),include_hours=False)
        select.assert_called_once_with(None,[],common_only=True,site_balance=True)
        self.assertEqual(r["last"],at(1800))
        self.assertEqual(read.call_count,len(selected))
        self.assertTrue(all(c.kwargs["strict_span"] for c in read.call_args_list))
        self.assertEqual(r["scenarios"]["native_branch_sum"]["coverage_pct"],100)

if __name__=="__main__":
    unittest.main()
