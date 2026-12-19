"""GEN-inclusive counter calendar: independent scopes, real zero, elapsed hours."""
import sys
import unittest
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo
from datetime import timezone
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import counter_estimates as ce
from standalone.counter_calendar import site_counter_calendar,hourly_windows

T=datetime(2026,12,10)
def at(h):return T+timedelta(hours=h)
def reading(v,state="exact"):
    return {"state":state,"value":D(v) if v is not None else None,
            "covered_seconds":3600 if v is not None else 0}
def fixture(n=4):
    return {(slot,k):[reading(0 if k=="generator_energy_total" and slot==1 else slot) for _ in range(n)]
            for slot in (1,2) for k in ce.SITE_COUNTERS}
def report(data,cutoff=at(2.5),errors=None):
    return site_counter_calendar([(T,at(4),"day","day")],cutoff,data,errors or {})["scenarios"]

class SiteCounterTests(unittest.TestCase):
    def test_zero_master_and_nonzero_slave_remain_separate(self):
        r=report(fixture())
        for x in r.values():
            s=x["summary"]
            self.assertEqual(s["matched_hours"],2)
            self.assertEqual(s["elapsed_complete_hours"],2)
            self.assertEqual(s["future_hours"],1)
            self.assertEqual(s["ongoing_hours"],1)
            self.assertEqual(s["coverage_pct"],100)
            self.assertEqual(s["channels"]["pv_energy_total"],6)
            self.assertEqual([h["state"] for h in x["hours"]],["exact","exact","ongoing","future"])
        self.assertEqual(r["master_only"]["summary"]["channels"]["generator_energy_total"],0)
        self.assertEqual(r["branch_sum"]["summary"]["channels"]["generator_energy_total"],4)
        self.assertEqual(r["master_only"]["summary"]["residual_kwh"],0)
        self.assertEqual(r["branch_sum"]["summary"]["residual_kwh"],4)

    def test_missing_slave_only_affects_branch_sum(self):
        s=fixture()
        s[2,"generator_energy_total"][0]=reading(None,"missing")
        r=report(s)
        self.assertEqual(r["master_only"]["summary"]["matched_hours"],2)
        self.assertEqual(r["branch_sum"]["summary"]["matched_hours"],1)
        self.assertEqual(r["branch_sum"]["summary"]["coverage_pct"],50)
        self.assertIsNone(r["branch_sum"]["hours"][0]["balance"])

    def test_missing_master_never_becomes_zero(self):
        s=fixture()
        del s[1,"generator_energy_total"]
        for r in report(s).values():
            self.assertEqual(r["summary"]["matched_hours"],0)
            self.assertIsNone(r["summary"]["channels"])
            self.assertIsNone(r["summary"]["residual_kwh"])

    def test_reset_or_partial_other_counter_blocks_both(self):
        s=fixture()
        s[1,"grid_import_total"][0]=reading(None,"reset")
        s[2,"load_energy_total"][1]=dict(reading(2),covered_seconds=3599)
        for r in report(s).values():
            self.assertEqual(r["summary"]["matched_hours"],0)

    def test_failed_stream_only_blocks_affected_scope(self):
        r=report(fixture(),errors={(2,"generator_energy_total"):"sample_limit"})
        self.assertEqual(r["master_only"]["state"],"available")
        self.assertEqual(r["branch_sum"]["state"],"sample_limit")
        self.assertIsNone(r["branch_sum"]["summary"]["channels"])

    def test_future_day_has_no_coverage_denominator(self):
        for r in report(fixture(),at(-1)).values():
            self.assertEqual(r["summary"]["future_hours"],4)
            self.assertEqual(r["summary"]["elapsed_complete_hours"],0)
            self.assertIsNone(r["summary"]["coverage_pct"])

    def test_dst_days_preserve_real_hours(self):
        z=ZoneInfo("Europe/Kyiv")
        for day,expected in ((datetime(2026,3,29),23),(datetime(2026,10,25),25)):
            lo=day.replace(tzinfo=z).astimezone(timezone.utc).replace(tzinfo=None)
            hi=(day+timedelta(days=1)).replace(tzinfo=z).astimezone(timezone.utc).replace(tzinfo=None)
            c=[(lo,hi,"day","day")]
            self.assertEqual(len(hourly_windows(c)),expected)
            r=site_counter_calendar(c,hi,fixture(expected),{})["scenarios"]["branch_sum"]["summary"]
            self.assertEqual(r["elapsed_complete_hours"],expected)
            self.assertEqual(r["matched_hours"],expected)
            self.assertEqual(r["coverage_pct"],100)

    def test_same_rule_variants_do_not_break_verified_counter_segments(self):
        base,variant="a"*64,"b"*64
        end=T+timedelta(seconds=60)
        def row(at,value,revision,state="recorded",quality="good"):
            return dict(observed_at_utc=at,value_decimal=D(value),mapping_revision=revision,
                        quality=quality,archive_evidence_state=state,unit="kWh")
        def report_pair(left,right):
            pts=ce.site_counter_continuity_points([left,right],(base,variant))
            return ce.counter_intervals(pts,[(T,right["observed_at_utc"])],right["observed_at_utc"])[0]
        left=row(T,10,base)
        right=row(end,11,variant)
        result=report_pair(left,right)
        self.assertEqual(result["state"],"exact")
        self.assertEqual(result["value"],D(1))
        self.assertEqual(right["mapping_revision"],variant)
        self.assertEqual(report_pair(left,row(end,9,variant))["state"],"reset")
        self.assertEqual(report_pair(left,row(end,11,"c"*64))["state"],"invalid")
        self.assertEqual(report_pair(left,row(end,11,variant,"missing_or_mismatched"))["state"],"invalid")
        self.assertEqual(report_pair(left,row(end,11,variant,quality="bad"))["state"],"invalid")
        self.assertIn("gap",report_pair(left,row(T+timedelta(seconds=121),11,variant))["reasons"])
        # Other analytics retain their original mapping barrier.
        raw=ce.counter_intervals([(T,D(10),base),(end,D(11),variant)],[(T,end)],end)[0]
        self.assertIn("mapping_change",raw["reasons"])

    def test_strict_sql_does_not_filter_invalid_outer_samples(self):
        sql=ce.site_counter_rows_sql()
        for fragment in ("b.enabled=1","b.serial_number=d.serial_number",
                         "e.mapping_revision=b.mapping_revision","b.signal_id=m.signal_id",
                         "f.function_code=b.function_code","f.start_address<=b.start_address",
                         "JSON_EXTRACT(b.rule_json","fs.value_decimal=m.value_decimal",
                         "p.status='complete'","p.slave_id=m.device_id",
                         "p.request_count=p.response_count","p.exception_count=0",
                         "cf.field_key='p3_0139'","LEFT JOIN rakurs_decoder_bindings b",
                         "WHERE s.signal_key=%s ORDER BY m.observed_at_utc LIMIT %s"):
            self.assertIn(fragment,sql)
        self.assertEqual(sql.count("%s"),5)
        self.assertNotIn("rakurs_decoder_bindings",ce.joined_counter_rows_sql())

    def test_opt_in_api_uses_site_counter_report_not_legacy_cache(self):
        from unittest.mock import patch
        from standalone import app as m, grid_load_blueprint as grid_load_routes
        report={"method":"site_counter_calendar_v1","scenarios":{},"aggregation_verified":False}
        with m.app.test_request_context("/api/v1/energy/balance?period=day&date=2026-12-10&method=site-counter-v1"):
            with patch.object(m,"bounded_site_counter_balance",return_value=report) as selected:
                with patch.object(m,"materialized_daily_report",side_effect=AssertionError("legacy cache")):
                    result=grid_load_routes.energy_balance().get_json()
        selected.assert_called_once_with(datetime(2026,12,10),"day")
        self.assertEqual(result,report)

    def test_unverified_pair_fails_before_query(self):
        from unittest.mock import patch
        from standalone import app as m, grid_load_blueprint as grid_load_routes
        with patch.object(m,"parallel_registered_devices",return_value=[]), patch.object(ce,"load_estimates",side_effect=AssertionError("query")):
            r=m.bounded_site_counter_balance(T,"day")
        self.assertEqual(r["reason"],"unverified_physical_pair")
        self.assertEqual(r["scenarios"],{})


if __name__=="__main__":
    unittest.main()
