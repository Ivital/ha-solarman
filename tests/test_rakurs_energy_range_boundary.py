"""Regression for explicit ranges and the live MySQL 8.0.45 day-boundary failure."""
import json
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import app as web, grid_load_blueprint as grid_load_routes

START = datetime(2026, 12, 15, 15, 49, 41, 894999)
END = START + timedelta(days=1)
MIDNIGHT = datetime(2026, 12, 15, 22)
NOW = datetime(2026, 12, 16, 18)

def sample(value, stamp):
    return json.dumps({"value": str(value), "observed_at": stamp.isoformat()})


def reading(day, value, stamp, base=Decimal(1000)):
    """Day `value` = cumulative total at `stamp` minus the total at Kyiv midnight (`base`)."""
    midnight = datetime.fromisoformat(day) - timedelta(hours=2)
    return {"day": day, "reading": sample(base + Decimal(str(value)), stamp),
            "before_midnight": sample(base, midnight - timedelta(seconds=20)),
            "after_midnight": sample(base, midnight + timedelta(seconds=10))}


class EnergyRangeBoundaryTests(unittest.TestCase):
    def test_both_days_have_independent_exact_parameters(self):
        rows = [reading("2026-12-15", "0", MIDNIGHT-timedelta(microseconds=1)),
                reading("2026-12-16", "3.5", END)]
        with patch.object(web, "rows", return_value=rows) as query:
            data = web.daily_pv_readings(2, START, END, details=True, now=NOW)
        query.assert_called_once()
        sql, params = query.call_args.args
        self.assertNotIn("WITH bounds", sql)
        self.assertNotIn("b.lo", sql)
        self.assertEqual(sql.count("FORCE INDEX (PRIMARY)"), 6)
        self.assertEqual(sql.count("ORDER BY m.observed_at_utc DESC LIMIT 1"), 4)
        self.assertEqual(sql.count("ORDER BY m.observed_at_utc ASC LIMIT 1"), 2)
        self.assertEqual(sql.count("CAST(%s AS DATETIME(6))"), 14)
        self.assertEqual(sql.count("signal_key='pv_energy_total'"), 6)
        self.assertNotIn("pv_energy_today", sql)
        span = timedelta(hours=6)
        first_midnight = MIDNIGHT - timedelta(days=1)
        self.assertEqual(params, ("2026-12-15", 2, START, MIDNIGHT, END,
                                  2, first_midnight, first_midnight-span, 2, first_midnight, first_midnight+span,
                                  "2026-12-16", 2, MIDNIGHT, MIDNIGHT+timedelta(days=1), END,
                                  2, MIDNIGHT, MIDNIGHT-span, 2, MIDNIGHT, MIDNIGHT+span))
        self.assertEqual([row["value"] for row in data], [Decimal(0), Decimal("3.5")])
        self.assertEqual([row["state"] for row in data], ["partial", "ongoing"])
        self.assertEqual(data[1]["observed_at_utc"], END)
        self.assertTrue(all(not row["coverage_verified"] for row in data))

    def test_bad_mysql_row_cannot_be_used_even_in_legacy_view(self):
        for details in (False, True):
            for stamp in (datetime(2026,12,4,20,24,42,390662), MIDNIGHT, START-timedelta(microseconds=1)):
                with self.subTest(details=details,stamp=stamp), patch.object(
                        web, "rows", return_value=[reading("2026-12-15", "0", stamp)]):
                    with self.assertRaisesRegex(ValueError, "Invalid daily PV reading"):
                        web.daily_pv_readings(2,START,END,details=details,now=NOW)
        with patch.object(web,"rows",return_value=[reading("2026-12-16",0,END+timedelta(microseconds=1))]):
            with self.assertRaisesRegex(ValueError,"Invalid daily PV reading"):
                web.daily_pv_readings(2,START,END,details=True,now=NOW)

    def test_missing_future_and_real_zero_remain_distinct(self):
        start = datetime(2026,12,14,22)
        end = datetime(2026,12,17,22)
        with patch.object(web,"rows",return_value=[
            {"day":"2026-12-15","reading":None},
            reading("2026-12-16",0,datetime(2026,12,16,17)),
        ]) as query:
            data = web.daily_pv_readings(2,start,end,details=True,now=NOW)
        self.assertEqual([r["state"] for r in data],["missing","ongoing","future","future"])
        self.assertEqual([r["value"] for r in data],[None,Decimal(0),None,None])
        self.assertEqual(len(query.call_args.args[1]),22)
        with patch.object(web,"rows",return_value=[reading("2026-12-16",0,END)]):
            self.assertEqual(web.daily_pv_readings(2,START,END),[{"day":"2026-12-16","value":Decimal(0)}])

    def test_dst_days_remain_23_and_25_hours(self):
        for start, hours in [(datetime(2026,3,28,22),23),(datetime(2026,10,24,21),25)]:
            end = start + timedelta(hours=hours,microseconds=-1)
            with patch.object(web,"rows",return_value=[]) as query:
                data=web.daily_pv_readings(2,start,end,details=True,now=end+timedelta(days=2))
            self.assertEqual(len(data),1)
            self.assertEqual(data[0]["calendar_end"]-data[0]["calendar_start"],timedelta(hours=hours))
            self.assertEqual(query.call_args.args[1][2:5],(start,end+timedelta(microseconds=1),end))
            self.assertEqual(query.call_args.args[1][6],start)

    def test_explicit_range_does_not_scan_full_archive(self):
        url="/api/v1/energy?period=range&start="+START.isoformat()+"Z&end="+END.isoformat()+"Z&daily_details=1"
        with web.app.test_request_context(url), patch.object(web,"selected_overview_device_id",return_value=2), \
             patch.object(web,"one",return_value={"present":1}) as one, \
             patch.object(web,"rows",return_value=[]) as rows, \
             patch.object(web,"daily_pv_readings",return_value=[]) as daily:
            data=grid_load_routes.energy().get_json()
        self.assertEqual(data["anchor"],END.isoformat()+"Z")
        self.assertEqual(data["start"],START.isoformat()+"Z")
        one.assert_called_once()
        self.assertIn("LIMIT 1",one.call_args.args[0])
        self.assertNotIn("MAX(",one.call_args.args[0])
        self.assertEqual(rows.call_args.args[1][-2:],(START,END))
        daily.assert_called_once_with(2,START,END,details=True)
        with web.app.test_request_context(url), patch.object(web,"selected_overview_device_id",return_value=2), \
             patch.object(web,"one",return_value=None), patch.object(web,"rows") as rows:
            data=grid_load_routes.energy().get_json()
            self.assertIsNone(data["anchor"])
            self.assertEqual(data["counters"],[])
            rows.assert_not_called()

if __name__ == "__main__":
    unittest.main()
