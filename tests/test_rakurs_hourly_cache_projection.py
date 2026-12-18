"""Check cached projection equivalence without changing counter semantics."""
from copy import deepcopy
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import app as web
from standalone import counter_calendar as cc

def fixture(day):
    bounds=web.profile_bounds(day,"day")
    buckets=[]
    for index,(lo,hi,label,local_key) in enumerate(bounds):
        common={k:Decimal("1.25") for k in ("pv",*cc.COUNTERS[1:])}
        buckets.append({"start":lo,"end":hi,"label":label,"local_key":local_key,
                        "state":"exact" if index%2==0 else "incomplete",
                        "common":{"matched_hours":int(index%2==0),"channels":common if index%2==0 else None},
                        "balance":None,"channels":{"pv":{"value":Decimal("0") if index%2==0 else None}}})
    return {"state":"available","period":"day","method":cc.METHOD,"errors":[],
            "counter_scope":"branch_gross_sum","physical_scope_verified":False,
            "aggregation_verified":False,"date":day.date().isoformat(),
            "cutoff_utc":bounds[-1][1]+timedelta(hours=1),
            "summary":{"matched_hours":sum(b["common"]["matched_hours"] for b in buckets)},
            "buckets":buckets}

def cached(report):
    return {**web.serialize(report),"report_cache":{"origin":"materialized_daily_report",
             "generated_utc":"2026-12-16T20:00:00+00:00","max_age_seconds":300}}

class HourlyCacheProjectionTests(unittest.TestCase):
    def test_complete_payload_equivalence_with_dst_and_comparison(self):
        for day in (datetime(2026,3,29),datetime(2026,10,25),datetime(2026,12,16)):
            current=fixture(day);prior=fixture(day-timedelta(days=1))
            for compare in (False,True):
                with self.subTest(day=day,compare=compare):
                    want=web.serialize(cc.hourly_branch_report(current,prior if compare else None))
                    got=web.serialize(cc.hourly_cached_branch_report(cached(current),cached(prior) if compare else None))
                    metadata=got.pop("report_cache")
                    self.assertEqual(got,want)
                    self.assertEqual(metadata["current"]["source_cutoff_utc"],web.serialize(current["cutoff_utc"]))
                    self.assertEqual(bool(metadata["previous"]),compare)
    def test_invalid_cache_is_rejected(self):
        report=cached(fixture(datetime(2026,12,16)))
        for update in ({"aggregation_verified":True},{"period":"month"},{"errors":["sample_limit"]},
                       {"state":"unavailable"}):
            with self.assertRaises(ValueError):
                cc.hourly_cached_branch_report({**report,**update})
        invalid=deepcopy(report)
        invalid["buckets"][1]["start"]=invalid["buckets"][0]["start"]
        with self.assertRaises(ValueError):
            cc.hourly_cached_branch_report(invalid)
        with self.assertRaises(ValueError):
            cc.hourly_cached_branch_report(report,cached(fixture(datetime(2026,12,14))))

if __name__=="__main__":
    unittest.main()
