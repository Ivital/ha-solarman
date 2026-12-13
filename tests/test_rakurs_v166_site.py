"""Exercise actual five-minute integration, rollup and two GEN counter calendars."""
from datetime import date, datetime, timedelta
from decimal import Decimal as D
import json
import unittest
from unittest.mock import patch

from deploy.rakurs.standalone import site_history, site_rollup, counter_calendar, counter_estimates
from manual_rakurs_v166_site import bounds, reconcile


def wire(obj):
    return json.loads(json.dumps(obj,default=lambda v:v.isoformat()+"Z" if isinstance(v,datetime) else str(v)))


class DayTests(unittest.TestCase):
    def test_hour_support(self):
        day=date(2026,12,12)
        lo,hi=[v.replace(tzinfo=None) for v in bounds(day)]
        streams={(slot,k):[(lo+timedelta(minutes=i),D(v)) for i in range(1441)]
                 for slot,k,v in [(1,"pv",2),(2,"pv",1),(1,"grid",1),(2,"grid",-1),
                                 (1,"load",1),(2,"load",2),(1,"battery",-1),(2,"battery",1),
                                 (1,"external_ct",-1),(1,"generator",0)]}
        # One gap affects only the external CT, one other hour has no GEN #2.
        del streams[1,"external_ct"][5:12]
        report=site_history.build(streams,lo,hi)
        report.update(source_signature="a"*64,source_cutoff_utc=hi)
        daily=site_rollup.record(day,report)
        totals=site_rollup.aggregate([daily],day,"day",hi,"a"*64)
        readings={(n,k):[{"state":"exact","value":D(n if k!="generator_energy_total" or n==2 else 0),
                          "covered_seconds":3600} for _ in range(24)]
                  for n in (1,2) for k in counter_estimates.SITE_COUNTERS}
        readings[2,"generator_energy_total"][1]={"state":"missing","value":None,"covered_seconds":0}
        counters=counter_calendar.site_counter_calendar([(lo,hi,"d","d")],hi,readings,{})
        counters["date"]=day.isoformat()
        a,b,c=map(wire,(report,totals,counters))
        with patch("manual_rakurs_v166_site.emit") as log:
            self.assertEqual(reconcile(day,a,b,c),22)
            diff=log.call_args.kwargs["counter_minus_integral_kwh"]
            self.assertAlmostEqual(diff["gen_counter_slot2"],44)
            self.assertAlmostEqual(diff["grid_vs_master_ct"],22)
            self.assertAlmostEqual(diff["grid"],0)
            self.assertAlmostEqual(diff["load"],0)
            c["scenarios"]["branch_sum"]["hours"][2]["start"]=a["start"]
            with self.assertRaisesRegex(ValueError,"counter axis"):
                reconcile(day,a,b,c)
            b["scenarios"]["native_branch_sum"]["totals"]["load"]["positive_kwh"]="73"
            with self.assertRaisesRegex(ValueError,"rollup"):
                reconcile(day,a,b,c)

    def test_grid_split_uses_only_shared_five_minutes(self):
        from manual_rakurs_v166_grid_split import grid_split
        from deploy.rakurs.standalone import common_power_history as history
        day=date(2026,12,12)
        lo,hi=[v.replace(tzinfo=None) for v in bounds(day)]
        # CT equals slot 1. Slot 2 contributes 1.5 kW even with reversed slot 1.
        streams={(n,k):[(lo+timedelta(minutes=i),D(v)) for i in range(1441)]
                 for n,k,v in [(1,"pv",2),(2,"pv",1),(1,"grid",-1),(2,"grid","1.5"),
                               (1,"load",1),(2,"load",2),(1,"battery",-1),(2,"battery",1)]}
        branches=history.build_history(streams,lo,hi,soc_streams={},utc_grid=True)
        branches.update(data_source="mysql",signal_key="grid_power",scope="common_eight_stream_history")
        streams[1,"external_ct"]=list(streams[1,"grid"])
        streams[1,"generator"]=[(t,D(0)) for t,v in streams[1,"grid"]]
        site=site_history.build(streams,lo,hi)
        site.update(data_source="mysql")
        a,b=wire(branches),wire(site)
        result=grid_split(day,a,b)
        self.assertEqual(result["matched"],288)
        self.assertEqual(D(result["sum_minus_ct1"]["net_kwh"]),36)
        self.assertEqual(D(result["slot1_minus_ct1"]["mean_abs_kw"]),0)
        r=a["buckets"][0]
        r.update(state="partial",covered_seconds=299,branch_values=None)
        self.assertEqual(grid_split(day,a,b)["matched"],287)
        a["buckets"][1]["branch_values"]["grid2"]=2
        with self.assertRaisesRegex(ValueError,"branch sum"):
            grid_split(day,a,b)
        a["buckets"][1]["start"]=a["first"]
        with self.assertRaisesRegex(ValueError,"misaligned"):
            grid_split(day,a,b)

    def test_kyiv_clock(self):
        for day,hours in [(date(2026,3,29),23),(date(2026,10,25),25)]:
            lo,hi=bounds(day)
            self.assertEqual(hi-lo,timedelta(hours=hours))
