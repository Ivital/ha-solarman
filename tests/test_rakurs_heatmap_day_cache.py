"""Month heatmap: closed Kyiv days come from materialized day files, the open day from MySQL."""
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import app as web, daily_report_cache as cache, grid_load_blueprint as grid_routes, counter_estimates as ce

DEVICES = [{"id": 1, "device_key": "deye_inverter_1", "slot_no": 1},
           {"id": 2, "device_key": "deye_inverter_2", "slot_no": 2}]


def reading(value, lo):
    return {"state": "exact", "value": D(value), "covered_kwh": D(value), "covered_seconds": 3600.0,
            "expected_seconds": 3600.0, "coverage_pct": 100.0, "boundary_interpolated": False, "segments": 120,
            "max_gap_seconds": 31.0, "first_at": lo, "last_at": lo + timedelta(minutes=59), "reasons": []}


SIGNATURE = "r" * 64


def fake_estimates(value):
    def load(open_db, evidence, devices, requests, buckets, site_counters=False, minute_boundaries=False):
        assert site_counters and evidence is None and not minute_boundaries   # B14: strict qualification
        return (buckets[-1][1] + timedelta(hours=3),
                {tuple(r): [reading(value, lo) for lo, *_ in buckets] for r in requests}, {})
    return load


class HeatmapDayCacheTests(unittest.TestCase):
    def test_unverified_pair_reads_nothing_from_files(self):
        with web.app.test_request_context("/api/v1/energy/heatmap"), \
             patch.dict(web.app.config, {"TESTING": False}), \
             patch.object(cache, "configured_path", return_value=Path("/nonexistent/daily-reports.json")), \
             patch.object(cache, "site_ledger_signature", side_effect=ValueError("Unverified physical counter pair")), \
             patch.object(cache, "read_heatmap_day", side_effect=AssertionError("file read")), \
             patch.object(ce, "load_estimates", side_effect=fake_estimates("1")):
            _, _, _, meta = grid_routes.cached_branch_heatmap(DEVICES, ce.branch_heatmap_members("pv"),
                                                             cache.kyiv_day_hours(date(2026, 12, 7)), None)
        self.assertEqual(meta["materialized_days"], [])

    def test_day_hours_match_the_month_buckets_including_dst(self):
        for month, day in (("2026-12", date(2026, 12, 7)), ("2026-10", date(2026, 10, 25)), ("2026-03", date(2026, 3, 29))):
            month_buckets = web.heatmap_month_bounds(month)
            hours = cache.kyiv_day_hours(day)
            self.assertIn(hours[0], month_buckets)
            start = month_buckets.index(hours[0])
            self.assertEqual(month_buckets[start:start + len(hours)], hours)
        self.assertEqual(len(cache.kyiv_day_hours(date(2026, 10, 25))), 25)
        self.assertEqual(len(cache.kyiv_day_hours(date(2026, 3, 29))), 23)

    def test_publish_and_read_round_trip_and_refusals(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "daily-reports.json"
            day = date(2026, 12, 7)
            sig = patch.object(cache, "site_ledger_signature", return_value=(SIGNATURE, None))
            sig.start()
            self.addCleanup(sig.stop)
            with patch.object(ce, "load_estimates", side_effect=fake_estimates("1.25")):
                self.assertTrue(cache.publish_heatmap_day(path, day, DEVICES, None))
            bounds = cache.kyiv_day_hours(day)
            got = cache.read_heatmap_day(path, day, SIGNATURE, bounds, ((1, "pv_energy_total"), (2, "pv_energy_total")))
            self.assertEqual(len(got[(2, "pv_energy_total")]), 24)
            self.assertEqual(got[(2, "pv_energy_total")][0]["value"], D("1.25"))
            self.assertEqual(got[(1, "pv_energy_total")][3]["first_at"], bounds[3][0])
            # B19: another commissioned revision family (or registration) is another key
            self.assertIsNone(cache.read_heatmap_day(path, day, "s" * 64, bounds, ((1, "pv_energy_total"),)))
            self.assertIsNone(cache.read_heatmap_day(path, day + timedelta(days=1), SIGNATURE,
                                                     cache.kyiv_day_hours(day + timedelta(days=1)), ((1, "pv_energy_total"),)))
            self.assertIsNone(cache.read_heatmap_day(path, day, SIGNATURE, bounds, ((1, "unknown_total"),)))

            def open_day(open_db, evidence, devices, requests, buckets, site_counters=False, minute_boundaries=False):
                return buckets[-1][1], {tuple(r): [reading("1", lo) for lo, *_ in buckets] for r in requests}, {}
            with patch.object(ce, "load_estimates", side_effect=open_day):
                self.assertFalse(cache.publish_heatmap_day(path, day + timedelta(days=2), DEVICES, None))

            def capped(open_db, evidence, devices, requests, buckets, site_counters=False, minute_boundaries=False):
                cutoff, res, _ = fake_estimates("1")(open_db, evidence, devices, requests, buckets, site_counters=True)
                return cutoff, res, {(2, "pv_energy_total"): "sample_limit"}
            with patch.object(ce, "load_estimates", side_effect=capped):
                self.assertFalse(cache.publish_heatmap_day(path, day + timedelta(days=3), DEVICES, None))

    def test_web_heatmap_reads_closed_days_from_files_and_only_the_open_days_live(self):
        members = ce.branch_heatmap_members("pv")
        buckets = web.heatmap_month_bounds("2026-12")
        stored = {date(2026, 12, d) for d in range(1, 27)}           # 1–26 Dec materialized

        def read_day(path, day, signature, bounds, wanted):
            assert signature == SIGNATURE
            return {m: [reading("2", lo) for lo, *_ in bounds] for m in wanted} if day in stored else None
        live_calls = []

        def live(open_db, evidence, devices, requests, run, site_counters=False, minute_boundaries=False):
            live_calls.append((run[0][0], run[-1][1]))
            return fake_estimates("3")(open_db, evidence, devices, requests, run, site_counters=site_counters)

        class Now(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 27, 21, 0, tzinfo=tz)
        with web.app.test_request_context("/api/v1/energy/heatmap?month=2026-12&metric=pv&method=branch-bounded-v1"), \
             patch.dict(web.app.config, {"TESTING": False}), patch.object(web, "datetime", Now), \
             patch.object(cache, "configured_path", return_value=Path("/nonexistent/daily-reports.json")), \
             patch.object(cache, "site_ledger_signature", return_value=(SIGNATURE, None)), \
             patch.object(cache, "read_heatmap_day", side_effect=read_day), \
             patch.object(ce, "load_estimates", side_effect=live):
            cutoff, results, errors, meta = grid_routes.cached_branch_heatmap(DEVICES, members, buckets, None)
        self.assertEqual(len(meta["materialized_days"]), 26)
        self.assertEqual(meta["live_days"], ["2026-12-" + str(d) for d in range(27, 32)])
        self.assertEqual(len(live_calls), 1)                         # one contiguous run 27–31 Dec
        self.assertEqual(live_calls[0][0], datetime(2026, 12, 26, 22))
        self.assertEqual(results[(2, "pv_energy_total")][0]["value"], D("2"))
        self.assertEqual(results[(2, "pv_energy_total")][-1]["value"], D("3"))
        self.assertTrue(all(r is not None for m in results for r in results[m]))
        report = ce.heatmap(DEVICES, buckets, cutoff, results, errors, "pv", members)
        self.assertEqual(report["cells"][0]["value"], D("4"))

    def test_tests_and_fresh_requests_never_read_files(self):
        members = ce.branch_heatmap_members("load")
        buckets = cache.kyiv_day_hours(date(2026, 12, 7))
        with web.app.test_request_context("/api/v1/energy/heatmap?fresh=1"), \
             patch.dict(web.app.config, {"TESTING": False}), \
             patch.object(cache, "read_heatmap_day", side_effect=AssertionError("file read")), \
             patch.object(ce, "load_estimates", side_effect=fake_estimates("1")):
            _, _, _, meta = grid_routes.cached_branch_heatmap(DEVICES, members, buckets, None)
        self.assertEqual(meta["materialized_days"], [])


if __name__ == "__main__":
    unittest.main()
