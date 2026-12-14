"""Daily counter ledger preserves branch sums and genuine missing intervals."""
import sys
import tempfile
import unittest
from datetime import datetime,date,timedelta,timezone
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import daily_report_cache as cache
from standalone import counter_estimates as ce
from standalone import counter_calendar as cc

def bounds(day,period):
    z=ZoneInfo("Europe/Kyiv")
    lo=day.replace(tzinfo=z).astimezone(timezone.utc).replace(tzinfo=None)
    hi=(day+timedelta(days=1)).replace(tzinfo=z).astimezone(timezone.utc).replace(tzinfo=None)
    if period=="day":return cc.hourly_windows([(lo,hi,"","")])
    return [(lo,hi,"01","2026-12-01")]

def serialize(x):
    if isinstance(x,dict):return {k:serialize(v) for k,v in x.items()}
    if isinstance(x,list):return [serialize(v) for v in x]
    if isinstance(x,datetime):return cache.utc(x)
    if isinstance(x,D):return str(x)
    return x

class LedgerTest(unittest.TestCase):
    def test_daily_roundtrip_and_missing_day(self):
        selected=datetime(2026,12,1)
        days=[selected,selected+timedelta(days=1)]
        daily=bounds(selected,"day")
        calendar=[bounds(d,"month")[0] for d in days]
        cutoff=daily[-1][1]+timedelta(hours=25)
        devices=[dict(id=i,slot_no=i,device_key="d"+str(i)) for i in (1,2)]
        keys=[(slot,key) for slot in (1,2) for key in ce.COUNTERS]
        readings={k:[dict(state="estimated",value=D(0 if k[1]=="grid_export_total" else k[0]),covered_seconds=3600) for _ in daily] for k in keys}
        readings[(1,"load_energy_total")][0]=dict(state="missing",value=None,covered_seconds=0)
        raw=ce.profile(devices,daily,cutoff,readings,{},"day",selected.date().isoformat(),True)
        expected=cc.calendar_report(raw,daily,branch_sum=True)
        with tempfile.TemporaryDirectory() as work:
            path=Path(work)/"daily.json"
            self.assertTrue(cache.publish_calendar_day(path,selected.date(),devices,daily,serialize(expected)))
            result=cache.calendar_profile(path,selected,"month",devices,calendar,bounds,cutoff.replace(tzinfo=timezone.utc))
            self.assertEqual(result["summary"]["matched_intervals"],23)
            self.assertEqual(result["summary"]["channels"],expected["summary"]["channels"])
            self.assertEqual(result["buckets"][0]["channels"]["grid_export_total"]["value"],D(0))
            self.assertIsNone(result["buckets"][1]["channels"]["grid_export_total"]["available_kwh"])
            self.assertEqual(result["report_cache"]["missing_days"],["2026-12-02"])
            self.assertIsNone(cache.read_calendar_day(path,selected.date(),[dict(d,device_key="other") for d in devices],daily,cutoff.replace(tzinfo=timezone.utc)))
    def test_reject_invalid_hour(self):
        for row in (dict(state="estimated",value=None,covered_seconds=3600),
                    dict(state="estimated",value="-1",covered_seconds=3600),
                    dict(state="future",value="0",covered_seconds=0)):
            with self.assertRaises(ValueError):cache.compact_reading(row)

if __name__=="__main__":unittest.main()
