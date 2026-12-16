"""Regression for explicit archive range and per-day PV lookup."""
import sys
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import app as web

START=datetime.fromisoformat("2026-12-15T15:49:41.894999")
END=datetime.fromisoformat("2026-12-16T15:49:41.894999")
NOW=datetime.fromisoformat("2026-12-16T16:51:00")
BOUND=datetime.fromisoformat("2026-12-15T22:00:00")
SIGNAL={"id":51,"unit":"кВт·год"}

class EnergyRangeBoundaries(unittest.TestCase):
    def test_indexed_independent_bounds_native_timestamps(self):
        readings=[
            {"day":"2026-12-15","value":Decimal("0"),"observed_at_utc":BOUND-timedelta(microseconds=1)},
            {"day":"2026-12-16","value":Decimal("6.8"),"observed_at_utc":END},
        ]
        with patch.object(web,"one",return_value=SIGNAL) as lookup, patch.object(web,"rows",return_value=readings) as read:
            result=web.daily_pv_readings(2,START,END,details=True,now=NOW)
        lookup.assert_called_once()
        sql,args=read.call_args.args
        self.assertEqual(sql.count("FORCE INDEX (PRIMARY)"),2)
        self.assertEqual(sql.count("ORDER BY m.observed_at_utc DESC LIMIT 1"),2)
        self.assertNotIn("WITH bounds",sql)
        self.assertEqual(args,("2026-12-15",2,51,START,BOUND,END,
                               "2026-12-16",2,51,BOUND,BOUND+timedelta(days=1),END))
        self.assertEqual([r["value"] for r in result],[Decimal("0"),Decimal("6.8")])
        self.assertEqual([r["observed_at_utc"] for r in result],[readings[0]["observed_at_utc"],END])
        self.assertEqual([r["state"] for r in result],["partial","ongoing"])
        self.assertFalse(any(r["coverage_verified"] for r in result))

    def test_stale_or_out_of_bounds_not_accepted(self):
        for stamp in (datetime(2026,12,4,20,24,42,390662),START-timedelta(microseconds=1),BOUND):
            with self.subTest(stamp=stamp), patch.object(web,"one",return_value=SIGNAL), patch.object(web,"rows",return_value=[
                {"day":"2026-12-15","value":Decimal("0"),"observed_at_utc":stamp}
            ]):
                for details in (True,False):
                    with self.assertRaisesRegex(ValueError,"Invalid daily PV reading"):
                        web.daily_pv_readings(2,START,END,details=details,now=NOW)

    def test_missing_is_not_zero_and_future_not_queried(self):
        end=END+timedelta(days=2)
        with patch.object(web,"one",return_value=SIGNAL), patch.object(web,"rows",return_value=[]) as read:
            result=web.daily_pv_readings(2,START,end,details=True,now=NOW)
            self.assertEqual(len(read.call_args.args[1]),12)
        self.assertEqual(len(result),4)
        self.assertEqual([r["state"] for r in result],["partial","ongoing","future","future"])
        self.assertTrue(all(r["value"] is None and r["observed_at_utc"] is None for r in result))

    def test_explicit_range_never_scans_global_latest(self):
        with patch.object(web,"selected_overview_device_id",return_value=2), \
             patch.object(web,"one",side_effect=AssertionError("global latest scan forbidden")), \
             patch.object(web,"rows",return_value=[]) as read, \
             patch.object(web,"daily_pv_readings",return_value=[]) as daily:
            with web.app.test_request_context("/api/v1/energy?period=range&start=2026-12-15T15:49:41.894999Z&end=2026-12-16T15:49:41.894999Z&daily_details=1"):
                result=web.energy().get_json()
        daily.assert_called_once_with(2,START,END,details=True)
        self.assertEqual(read.call_args.args[1],(2,)+web.ENERGY_COUNTERS+(START,END))
        self.assertEqual(result["counters"],[])
        self.assertEqual(result["daily_details"],[])
        self.assertFalse(result["aggregate_verified"])

if __name__=="__main__":
    unittest.main()
