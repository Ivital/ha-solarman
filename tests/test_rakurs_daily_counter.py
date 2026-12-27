"""Daily consumption comes from cumulative totals: Deye No.2 clears its *_today registers all day."""
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import app as web, core_blueprint as core_routes, counter_estimates as ce

START = datetime(2026, 12, 26, 22, 0)      # Kyiv midnight 2026-12-27 (UTC+2)


class DayStartTests(unittest.TestCase):
    def test_kyiv_midnight_in_winter_summer_and_dst_change(self):
        self.assertEqual(ce.kyiv_day_start(datetime(2026, 12, 27, 14, 0)), (START, "2026-12-27"))
        self.assertEqual(ce.kyiv_day_start(datetime(2026, 12, 26, 22, 0))[1], "2026-12-27")
        self.assertEqual(ce.kyiv_day_start(datetime(2026, 12, 26, 21, 59))[1], "2026-12-26")
        self.assertEqual(ce.kyiv_day_start(datetime(2026, 7, 1, 10, 0)), (datetime(2026, 6, 30, 21, 0), "2026-07-01"))
        # 25 Oct 2026: clocks go back at 04:00 local, midnight is still UTC+3; the day has 25 hours.
        self.assertEqual(ce.kyiv_day_start(datetime(2026, 10, 25, 12, 0)), (datetime(2026, 10, 24, 21, 0), "2026-10-25"))
        self.assertEqual(ce.kyiv_day_start(datetime(2026, 10, 26, 12, 0))[0], datetime(2026, 10, 25, 22, 0))

    def test_exact_interpolated_and_refused_readings(self):
        exact = ce.day_start_reading((START, D("100.0")), (START + timedelta(seconds=30), D("100.1")), START, "d")
        self.assertEqual((exact["value"], exact["method"]), ("100.000", "sample_at_midnight"))
        mid = ce.day_start_reading((START - timedelta(minutes=30), D("100.0")), (START + timedelta(minutes=30), D("101.0")), START, "d")
        self.assertEqual((mid["value"], mid["method"]), ("100.500", "interpolated_between_samples"))
        wide = ce.day_start_reading((START - timedelta(hours=4), D(1)), (START + timedelta(hours=3), D(2)), START, "d")
        self.assertIsNone(wide)                                        # 7 h gap: no guess
        self.assertIsNone(ce.day_start_reading((START - timedelta(minutes=1), D(5)), (START + timedelta(minutes=1), D(4)), START, "d"))
        self.assertIsNone(ce.day_start_reading(None, (START + timedelta(seconds=5), D(1)), START, "d"))
        self.assertIsNone(ce.day_start_reading((START - timedelta(seconds=5), D(1)), None, START, "d"))
        self.assertIsNone(ce.day_start_reading((START + timedelta(seconds=5), D(1)), (START + timedelta(seconds=9), D(1)), START, "d"))

    def test_lookup_uses_two_indexed_reads_in_order(self):
        calls = []

        def one(sql, params):
            calls.append((sql, params))
            return {"at": START - timedelta(seconds=20), "value": D("17000.0")} if len(calls) == 1 else \
                   {"at": START + timedelta(seconds=40), "value": D("17000.1")}
        reading = ce.day_start_for(one, 7, "load_energy_total", datetime(2026, 12, 27, 14, 0))
        self.assertEqual(reading["kyiv_day"], "2026-12-27")
        self.assertEqual(reading["value"], "17000.033")
        self.assertEqual(calls[0][1][:2], (7, START))
        self.assertEqual(calls[1][1][:2], (7, START))
        self.assertEqual(calls[0][1][3], "load_energy_total")
        self.assertTrue(all("rakurs_verified_decoder" in c[0] and "FORCE INDEX (PRIMARY)" in c[0] for c in calls))
        self.assertIn("DESC LIMIT 1", calls[0][0])
        self.assertIn("ASC LIMIT 1", calls[1][0])


class LatestDayStartTests(unittest.TestCase):
    def total(self, stamp="2026-12-27T14:00:00"):
        return {"signal_key": "load_energy_total", "value_decimal": "17008.2", "unit": "кВт·год", "quality": "good",
                "ingest_source": "rakurs_verified_decoder", "observed_at_utc": stamp}

    def call(self, row, one_value):
        with web.app.test_request_context("/api/v1/latest?keys=load_energy_today,load_energy_total"), \
             patch.object(web, "selected_overview_device_id", return_value=2), \
             patch.object(web, "current_selected_signal_rows", return_value=[row]), \
             patch.object(web, "physical_metadata_reports", return_value={}), \
             patch.object(web, "one", side_effect=one_value):
            return core_routes.latest().get_json()["values"]

    def test_total_carries_its_day_start(self):
        pair = [{"at": START - timedelta(seconds=10), "value": D("17000.0")},
                {"at": START + timedelta(seconds=10), "value": D("17000.0")}]
        values = self.call(self.total(), pair)
        self.assertEqual(values["load_energy_total"]["day_start"]["value"], "17000.000")
        self.assertEqual(values["load_energy_total"]["day_start"]["kyiv_day"], "2026-12-27")

    def test_no_day_start_without_both_neighbours_or_on_database_error(self):
        self.assertNotIn("day_start", self.call(self.total(), [None, None])["load_energy_total"])
        import pymysql
        self.assertNotIn("day_start", self.call(self.total(), pymysql.err.OperationalError(2013, "lost"))["load_energy_total"])

    def test_daily_value_is_replaced_by_total_since_midnight(self):
        today = self.total() | {"signal_key": "load_energy_today", "value_decimal": "0.1"}
        pair = [{"at": START - timedelta(seconds=10), "value": D("16990.0")},
                {"at": START + timedelta(seconds=10), "value": D("16990.0")}]
        with web.app.test_request_context("/api/v1/latest?keys=load_energy_today"), \
             patch.object(web, "selected_overview_device_id", return_value=2), \
             patch.object(web, "current_selected_signal_rows", return_value=[today, self.total()]) as read, \
             patch.object(web, "physical_metadata_reports", return_value={}), \
             patch.object(web, "one", side_effect=pair):
            values = core_routes.latest().get_json()["values"]
        self.assertEqual(read.call_args.args[1], ("load_energy_today", "load_energy_total"))
        self.assertEqual(set(values), {"load_energy_today"})          # helper total is not returned
        self.assertEqual(D(values["load_energy_today"]["value_decimal"]), D("18.200"))
        self.assertTrue(values["load_energy_today"]["day_from_total"])
        self.assertEqual(values["load_energy_today"]["device_daily_register"], "0.1")

    def test_daily_value_kept_when_baseline_is_missing_or_of_another_day(self):
        today = self.total() | {"signal_key": "pv_energy_today", "value_decimal": "3.0"}
        total = self.total() | {"signal_key": "pv_energy_total"}
        self.assertIsNone(core_routes.daily_from_total(today, total))
        stale = total | {"day_start": {"value": "1", "kyiv_day": "2026-12-26"}}
        self.assertIsNone(core_routes.daily_from_total(today, stale))
        lower = total | {"day_start": {"value": "99999", "kyiv_day": "2026-12-27"}}
        self.assertIsNone(core_routes.daily_from_total(today, lower))
        ok = total | {"day_start": {"value": "17005.2", "kyiv_day": "2026-12-27"}}
        self.assertEqual(D(core_routes.daily_from_total(today, ok)["value_decimal"]), D("3.0"))

    def test_generator_and_grid_daily_values_follow_their_totals(self):
        self.assertEqual(core_routes.DAILY_FROM_TOTAL["generator_energy_today"], "generator_energy_total")
        self.assertEqual(core_routes.DAILY_FROM_TOTAL["generator_day_hours"], "generator_total_hours")
        self.assertEqual(core_routes.DAILY_FROM_TOTAL["grid_import_today"], "grid_import_total")
        self.assertEqual(set(core_routes.DAY_START_TOTALS), set(core_routes.DAILY_FROM_TOTAL.values()))
        def row(key, value):
            return {"signal_key": key, "value_decimal": value, "unit": "кВт·год", "quality": "good",
                    "ingest_source": "rakurs_verified_decoder", "observed_at_utc": "2026-12-27T14:00:00"}
        pair = [{"at": START - timedelta(seconds=10), "value": D("57.5")}, {"at": START + timedelta(seconds=10), "value": D("57.5")}]
        with web.app.test_request_context("/api/v1/latest?keys=generator_energy_today"), \
             patch.object(web, "selected_overview_device_id", return_value=2), \
             patch.object(web, "current_selected_signal_rows",
                          return_value=[row("generator_energy_today", "0.4"), row("generator_energy_total", "59.0")]) as read, \
             patch.object(web, "physical_metadata_reports", return_value={}), \
             patch.object(web, "one", side_effect=pair):
            values = core_routes.latest().get_json()["values"]
        self.assertEqual(read.call_args.args[1], ("generator_energy_today", "generator_energy_total"))
        self.assertEqual(D(values["generator_energy_today"]["value_decimal"]), D("1.500"))
        self.assertNotIn("generator_energy_total", values)

    def test_non_decoder_rows_get_no_day_start(self):
        row = self.total() | {"ingest_source": "legacy"}
        self.assertNotIn("day_start", self.call(row, [])["load_energy_total"])



class DailyPvTests(unittest.TestCase):
    """Slave Deye No.2 clears its PV daily register too; the day is pv_energy_total since midnight."""
    def test_day_is_total_since_midnight_and_refused_without_baseline(self):
        import json
        j = lambda v, t: json.dumps({"value": str(v), "observed_at": t.isoformat()})
        start, end, now = datetime(2026, 12, 22, 22), datetime(2026, 12, 24, 22), datetime(2026, 12, 25, 10)
        rows = [{"day": "2026-12-23", "reading": j("16950.0", datetime(2026, 12, 23, 21, 59)),
                 "before_midnight": j("16945.2", datetime(2026, 12, 22, 21, 59, 40)),
                 "after_midnight": j("16945.2", datetime(2026, 12, 22, 22, 0, 12))},
                {"day": "2026-12-24", "reading": j("16952.8", datetime(2026, 12, 24, 21, 59)),
                 "before_midnight": None, "after_midnight": j("16950.0", datetime(2026, 12, 23, 22, 0, 5))}]
        with patch.object(web, "rows", return_value=rows):
            data = web.daily_pv_readings(2, start, end, details=True, now=now)
        self.assertEqual(data[0]["value"], D("4.800"))
        self.assertEqual(data[0]["source"], "total_counter_delta_from_midnight")
        self.assertEqual(data[0]["day_start"]["method"], "interpolated_between_samples")
        self.assertIsNone(data[1]["value"])
        self.assertEqual(data[1]["state"], "missing")

    def test_solar_calendar_uses_total_since_midnight(self):
        from standalone import weather_pv_blueprint as wp
        devices = [{"id": 1, "slot_no": 1}, {"id": 2, "slot_no": 2}]
        h = lambda dev, t, v: {"device_id": dev, "observed_at_utc": t, "value_decimal": D(v)}
        hourly = [h(2, datetime(2026, 11, 30, 21, 59), "16900.0"),        # before the month: baseline for 1 Dec
                  h(2, datetime(2026, 12, 1, 8, 59), "16900.5"),
                  h(2, datetime(2026, 12, 1, 14, 59), "16904.8"),
                  h(2, datetime(2026, 12, 1, 21, 59), "16904.8"),          # next day's baseline
                  h(2, datetime(2026, 12, 2, 9, 59), "16906.0"),
                  h(1, datetime(2026, 12, 1, 9, 59), "8000.3")]             # slot 1 has no baseline: no kWh
        with web.app.test_request_context("/api/v1/solar/calendar?month=2026-12"), \
             patch.object(web, "parallel_registered_devices", return_value=devices), \
             patch.object(web, "rows", return_value=hourly) as read, \
             patch("standalone.pv_profile.load", return_value=None), \
             patch("standalone.pv_profile.load_topology", return_value=None):
            result = wp.solar_calendar().get_json()
        sql, params = read.call_args.args
        self.assertIn("signal_key='pv_energy_total'", sql)
        self.assertNotIn("pv_energy_today", sql)
        self.assertEqual(params[0], datetime(2026, 11, 30, 16))
        self.assertEqual(result["method"], "total_counter_delta_from_midnight_v1")
        self.assertAlmostEqual(float(result["days"]["2026-12-01"]["2"]["kwh"]), 4.8)
        self.assertEqual(result["days"]["2026-12-01"]["2"]["hours"], 3)
        self.assertAlmostEqual(float(result["days"]["2026-12-02"]["2"]["kwh"]), 1.2)
        self.assertNotIn("kwh", result["days"]["2026-12-01"]["1"])
        self.assertNotIn("2026-11-30", result["days"])


if __name__ == "__main__":
    unittest.main()
