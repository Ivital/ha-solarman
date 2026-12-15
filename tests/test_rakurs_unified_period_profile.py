import unittest
from datetime import date,timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))

from standalone.site_rollup import aggregate, interval_profile, record, SCHEMA
from standalone.site_history import build, SCOPES, CHANNELS
from standalone.site_history_materialized import decode
from standalone.energy_period_rollup import utc_midnight

SIGNATURE="a"*64

class UnifiedPeriodProfileTests(unittest.TestCase):
    def setUp(self):
        self.day=date(2026,12,14)
        self.lo=utc_midnight(self.day)
        self.hi=self.lo+timedelta(days=1)

    def snapshot(self):
        end=self.lo+timedelta(minutes=65)
        keys={(i,k) for i in (1,2) for k in ("pv","load","battery","grid")}
        keys|={(1,"generator"),(1,"external_ct")}
        streams={k:[(self.lo+timedelta(minutes=n),D(3 if k==(1,"generator") else 0))
                     for n in range(66)] for k in keys}
        result=build(streams,self.lo,end)
        result.update(source_signature=SIGNATURE,source_cutoff_utc=end)
        return record(self.day,result)

    def test_day_uses_exact_same_materialization(self):
        row=self.snapshot()
        report=aggregate([row],self.day,"day",self.lo+timedelta(minutes=70),SIGNATURE)
        for scope in SCOPES:
            profile=interval_profile(report,[row],{row["date"]:decode(row)},scope)
            self.assertEqual(profile["state"],"available")
            self.assertEqual(profile["granularity"],"hour")
            self.assertEqual(len(profile["buckets"]),24)
            a,b,c=profile["buckets"][:3]
            self.assertEqual(a["state"],"full")
            self.assertEqual(a["totals"]["generator"]["positive_kwh"],D(3))
            self.assertEqual(b["state"],"partial")
            self.assertEqual(b["covered_seconds"],D(300))
            self.assertEqual(b["elapsed_seconds"],D(600))
            self.assertEqual(b["totals"]["generator"]["positive_kwh"],D(".25"))
            self.assertEqual(c["state"],"future")
            self.assertIsNone(c["totals"])
            self.assertEqual(a["incoming_kwh"]+b["incoming_kwh"],
                             report["scenarios"][scope]["incoming_kwh"])

    def test_missing_daily_detail_is_not_zero_or_counter_fallback(self):
        row=self.snapshot()
        report=aggregate([row],self.day,"day",self.lo+timedelta(minutes=70),SIGNATURE)
        profile=interval_profile(report,[row],{},SCOPES[0])
        self.assertEqual(profile["state"],"detail_unavailable")
        self.assertEqual(profile["buckets"],[])
        self.assertGreater(report["scenarios"][SCOPES[0]]["covered_seconds"],0)

    def test_month_year_use_same_accepted_summary(self):
        totals={ch:{"positive_kwh":D(0),"negative_kwh":D(0)} for ch in CHANNELS}
        totals["generator"]["positive_kwh"]=D(7)
        totals["load"]["positive_kwh"]=D(6)
        row={"schema":SCHEMA,"date":self.day.isoformat(),"first":self.lo,"last":self.hi,
             "source_signature":SIGNATURE,"source_cutoff_utc":self.hi,
             "scenarios":{scope:{"grid_source":scope,"state":"estimated","covered_seconds":D(86400),
             "excluded_seconds":D(0),"coverage_pct":D(100),"totals":totals,
             "incoming_kwh":D(7),"outgoing_kwh":D(6),"residual_kwh":D(1)} for scope in SCOPES}}
        for period,count,index in (("month",31,13),("year",12,11)):
            report=aggregate([row],self.day,period,self.hi,SIGNATURE)
            profile=interval_profile(report,[row],{},SCOPES[0])
            self.assertEqual(len(profile["buckets"]),count)
            b=profile["buckets"][index]
            self.assertEqual(b["covered_seconds"],D(86400))
            self.assertEqual(b["incoming_kwh"],D(7))
            self.assertEqual(b["residual_kwh"],D(1))
            self.assertIsNone(profile["buckets"][0]["totals"])

    def test_dst_and_missing_are_explicit(self):
        for day,count in ((date(2026,3,29),23),(date(2026,10,25),25)):
            report=aggregate([],day,"day",utc_midnight(day+timedelta(days=1)),SIGNATURE)
            p=interval_profile(report,[],{},SCOPES[0])
            self.assertEqual(len(p["buckets"]),count)
            self.assertEqual(p["state"],"unavailable")
            self.assertTrue(all(b["state"]=="missing" and b["totals"] is None for b in p["buckets"]))

    def test_rebuild_required_snapshot_is_not_accepted(self):
        row=self.snapshot()
        report=aggregate([row],self.day,"day",self.hi,SIGNATURE)
        p=interval_profile(report,[row],{row["date"]:decode(row)},SCOPES[0])
        self.assertTrue(all(b["state"]=="missing" for b in p["buckets"]))
        self.assertEqual(report["scenarios"][SCOPES[0]]["days"][0]["state"],"needs_rebuild")

if __name__=="__main__":
    unittest.main()
