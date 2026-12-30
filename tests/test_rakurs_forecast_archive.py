"""Append-only weather and PV forecast archive, and the day API beside measured PV."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import app as module, forecast_archive as fa, pv_forecast, solar_forecast

DAY = datetime(2026, 12, 27)
CONFIG = {"provider": "noaa_gfs", "model_basis": "physical_topology", "arrays": [{"slot": 1, "kwp": 11.88}, {"slot": 2, "kwp": 11.88}]}


def iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace("+00:00", "Z")


def result(issued, value):
    first = (int(issued) // 3600 + 1) * 3600
    return {"provider": "NOAA GFS", "arrays": [
        {"slot": s, "hours": [{"start_utc": iso(t), "kw": value + s / 10, "gti_w_m2": 100.0} for t in range(first, first + 48 * 3600, 3600)]}
        for s in (1, 2)]}


def noaa_payload(issued):
    first = (int(issued) // 3600) * 3600
    stamps = list(range(first, first + 50 * 3600, 3600))
    return {"hourly": {"time": stamps, "shortwave_radiation": [50.] * len(stamps), "direct_radiation": [20.] * len(stamps),
                       "diffuse_radiation": [30.] * len(stamps), "direct_normal_irradiance": [40.] * len(stamps),
                       "temperature_2m": [-2.] * len(stamps)},
            "hourly_units": {"shortwave_radiation": "W/m²", "direct_radiation": "W/m²", "diffuse_radiation": "W/m²",
                             "direct_normal_irradiance": "W/m²", "temperature_2m": "°C"}}


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(prefix="rakurs-test-archive-")
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "forecast-archive.sqlite3"
        self.start = int(DAY.replace(tzinfo=timezone.utc).timestamp()) - 7200  # 00:00 Kyiv

    def test_missing_directory_is_reported_not_created(self):
        with self.assertRaises(FileNotFoundError):
            fa.connect(Path(self.dir.name) / "absent" / "x.sqlite3", write=True)
        self.assertEqual(fa.day_forecasts([self.start], self.start, path=self.path)["state"], "not_started")

    def test_pv_issues_are_append_only_and_selected_by_lead(self):
        early = self.start - 12 * 3600
        late = self.start - 3600
        self.assertEqual(fa.record_pv(result(early, 1.0), early, early - 3600, CONFIG, noaa_payload(early), self.path, now=early), 96)
        # The same issue again adds nothing; a later issue adds its own rows.
        self.assertEqual(fa.record_pv(result(early, 9.0), early, early - 3600, CONFIG, None, self.path, now=early), 0)
        self.assertEqual(fa.record_pv(result(late, 2.0), late, late - 3600, {**CONFIG, "x": 1}, None, self.path, now=late), 96)
        now = self.start + 5 * 3600
        out = fa.day_forecasts([self.start, self.start + 6 * 3600], now, 3, self.path)
        past = out["hours"][self.start]
        self.assertEqual(past["selection"], "prior_lead")
        # Only the issue made 3+ h before the hour counts for a completed hour.
        self.assertEqual(past["pv"][1]["forecast_kwh"], 1.1)
        self.assertEqual(past["pv"][2]["lead_hours"], 12)
        self.assertEqual(past["pv_weather"], {"ghi_wh_m2": 50.0, "temperature_c": -2.0})
        later = out["hours"][self.start + 6 * 3600]
        self.assertEqual(later["selection"], "latest")
        self.assertEqual(later["pv"][1]["forecast_kwh"], 2.1)
        self.assertIsNone(later["pv_weather"])  # the later issue carried no weather payload

    def test_met_issue_rows_and_units(self):
        issued = self.start - 6 * 3600
        hours = [{"start_utc": iso(t), "temperature_2m": 1.5, "cloud_cover": 80., "precipitation": .2,
                  "wind_speed_10m": 18., "wind_gusts_10m": 36.} for t in range(self.start, self.start + 3 * 3600, 3600)]
        self.assertEqual(fa.record_met(hours, issued, self.path, now=issued), 3)
        out = fa.day_forecasts([self.start], self.start + 7200, 3, self.path)
        met = out["hours"][self.start]["met"]
        self.assertEqual((met["temperature_c"], met["cloud_pct"], met["wind_ms"], met["gust_ms"]), (1.5, 80., 5., 10.))
        self.assertEqual(met["lead_hours"], 6)

    def test_cache_history_import_is_idempotent(self):
        issued = float(self.start - 10 * 3600)
        cached = {"history": [{"issued_at": issued, "model_cycle": int(issued) - 3600,
                               "rows": [[1, self.start, 1.5], [2, self.start, 0.5], [3, self.start, 1], [1, self.start + 1, 1], "x"]}]}
        self.assertEqual(fa.import_cache_history(cached, CONFIG, self.path), {"snapshots": 1, "rows": 2})
        self.assertEqual(fa.import_cache_history(cached, CONFIG, self.path), {"snapshots": 1, "rows": 0})
        con = sqlite3.connect(self.path)
        self.assertEqual(con.execute("SELECT DISTINCT source FROM pv_forecast").fetchall(), [("cache_import",)])
        con.close()
        self.assertEqual(fa.status(self.path)["pv_forecast"]["rows"], 2)

    def test_retention_prunes_old_hours(self):
        old = self.start - (fa.RETENTION_DAYS + 3) * 86400
        fa.record_pv(result(old, 1.0), old, None, CONFIG, None, self.path, now=old)
        fa.record_pv(result(self.start, 1.0), self.start, None, CONFIG, None, self.path, now=self.start)
        con = sqlite3.connect(self.path)
        self.assertEqual(con.execute("SELECT count(*) FROM pv_forecast WHERE start<?", (self.start,)).fetchone()[0], 0)
        con.close()

    def test_archive_failure_never_fails_a_refresh(self):
        with patch.object(fa, "record_pv", side_effect=sqlite3.OperationalError("locked")):
            pv_forecast.archive_issue({}, 1.0, 0, CONFIG, None)
        with patch.object(fa, "record_met", side_effect=OSError("read-only")):
            solar_forecast.archive_met([], 1.0)


class ArchiveApiTests(unittest.TestCase):
    def setUp(self):
        from standalone import pv_profile
        tmp = tempfile.TemporaryDirectory(prefix="rakurs-test-archive-api-")
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "forecast-archive.sqlite3"
        for target, value in ((pv_profile, Path(tmp.name) / "pv-profile.json"), (fa, self.path)):
            p = patch.object(target, "CONFIG" if target is pv_profile else "ARCHIVE", value)
            p.start(); self.addCleanup(p.stop)
        module.app.config.update(TESTING=True, SECRET_KEY="testing-only-secret-key-not-used-in-real-app",
                                 AUTH_READY=True, SESSION_COOKIE_SECURE=False)
        self.client = module.app.test_client()
        account = {"id": 123, "username": "admin", "role": "admin", "is_active": 1, "session_version": 1}
        for name, fn in (("one", lambda sql, params=(): account if "FROM rakurs_users WHERE id=%s" in sql else None),
                         ("rows", lambda sql, params=(): [])):
            p = patch.object(module, name, side_effect=fn)
            p.start(); self.addCleanup(p.stop)
        with self.client.session_transaction() as sess:
            sess["uid"] = 123; sess["ver"] = 1; sess["at"] = int(time.time()); sess["csrf"] = "csrf-for-tests"
        self.buckets = module.profile_bounds(DAY, "day")
        self.start = int(self.buckets[0][0].replace(tzinfo=timezone.utc).timestamp())

    def test_validation(self):
        self.assertEqual(self.client.get("/api/v1/weather/forecast-archive?date=2026-12-27&period=month").status_code, 400)
        self.assertEqual(self.client.get("/api/v1/weather/forecast-archive?date=2026-12-27&lead=5").status_code, 400)
        self.assertEqual(self.client.get("/api/v1/weather/forecast-archive?date=bad").status_code, 400)

    def test_day_with_outage_and_boundary_offsets(self):
        issued = self.start - 6 * 3600
        fa.record_pv(result(issued, 0.5), issued, issued - 3600, CONFIG, noaa_payload(issued), self.path, now=issued)
        devices = [dict(id=i, slot_no=i, device_key=f"deye_inverter_{i}") for i in (1, 2)]

        def counters(device_id, keys, buckets, tolerance=None):
            self.assertEqual(tolerance, module.COUNTER_BOUNDARY_TOLERANCE)
            out = []
            for i, (lo, hi, *_rest) in enumerate(buckets):
                if 2 <= i <= 13:
                    continue  # link/power outage: no reads at all
                first, last = lo + timedelta(seconds=3), hi + timedelta(seconds=1)
                if i in (1, 14):
                    first = lo + timedelta(minutes=47)
                out.append(dict(bucket=i, unit="kWh", n=110, valid_n=110, opening=D(0), closing=D("0.4"),
                                decreases=0, first_at=first, last_at=last, max_gap_us=33000000))
            return out

        now = (self.buckets[-1][1].replace(tzinfo=timezone.utc) + timedelta(hours=1)).timestamp()
        clock = type("Clock", (datetime,), {"now": classmethod(lambda cls, tz=None: datetime.fromtimestamp(now, tz))})
        with patch.object(module, "parallel_registered_devices", return_value=devices), \
             patch.object(module, "hourly_counter_rows", side_effect=counters), \
             patch.object(module, "datetime", clock):
            r = self.client.get("/api/v1/weather/forecast-archive?date=2026-12-27")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertEqual(len(data["hours"]), 24)
        self.assertEqual(data["boundary_tolerance_seconds"], 30)
        statuses = [h["actual"]["1"]["status"] for h in data["hours"]]
        self.assertEqual(statuses.count("missing"), 12)
        self.assertEqual(statuses.count("partial"), 2)
        self.assertEqual(statuses.count("full"), 10)
        first = data["hours"][0]
        self.assertEqual(first["selection"], "prior_lead")
        self.assertEqual(first["actual"]["1"]["boundary_offsets_seconds"], [3.0, 1.0])
        self.assertAlmostEqual(first["actual_kwh"], 0.8)
        self.assertAlmostEqual(first["forecast_kwh"], 1.3)
        self.assertEqual(first["pv_weather"]["ghi_wh_m2"], 50.0)
        self.assertEqual(data["summary"]["matched_hours"], 10)
        self.assertEqual(data["archive"]["state"], "available")
        json.dumps(data)

    def test_future_day_needs_no_counters(self):
        now = self.start - 86400
        clock = type("Clock", (datetime,), {"now": classmethod(lambda cls, tz=None: datetime.fromtimestamp(now, tz))})
        with patch.object(module, "parallel_registered_devices", side_effect=AssertionError("no counters")), \
             patch.object(module, "datetime", clock):
            data = self.client.get("/api/v1/weather/forecast-archive?date=2026-12-27").get_json()
        self.assertEqual({h["state"] for h in data["hours"]}, {"future"})
        self.assertEqual(data["archive"]["state"], "not_started")


if __name__ == "__main__":
    unittest.main()
