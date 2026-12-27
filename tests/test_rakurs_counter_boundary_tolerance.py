"""Forecast and resource comparisons accept the real scheduled boundary reads.

The poller reads the hour boundary 0-15 s after the UTC hour and keeps that
physical time. Exact-microsecond matching therefore never matched a live hour
("Немає зіставлених завершених годин"). These tests use the offsets seen on
the live archive on 27.12.2026 (0.1-7.3 s) and a link/power outage
(01:09-14:47 Kyiv) to pin the reasons reported for every hour.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import app as m

TOL = m.COUNTER_BOUNDARY_TOLERANCE
S = lambda seconds: timedelta(seconds=seconds)


def counter(lo, hi, value, first=0.0, last=0.0, gap=33):
    return dict(unit="kWh", n=110, valid_n=110, opening=D(0), closing=D(str(value)), decreases=0,
                first_at=lo + S(first), last_at=hi + S(last), max_gap_us=gap * 1000000)


class BoundaryRuleTests(unittest.TestCase):
    def test_tolerance_constant_matches_ledger_window(self):
        self.assertEqual(TOL, timedelta(seconds=30))

    def test_exact_rule_unchanged_without_tolerance(self):
        lo = datetime(2026, 12, 27, 13); hi = lo + timedelta(hours=1)
        self.assertTrue(m.boundary_complete(lo, hi, lo, hi))
        self.assertFalse(m.boundary_complete(lo + S(0.1), hi, lo, hi))

    def test_real_offsets_close_the_window(self):
        lo = datetime(2026, 12, 27, 13); hi = lo + timedelta(hours=1)
        for first, last in ((7.341236, 0.102437), (2, 15), (0, 29.999), (0.1, 0)):
            self.assertTrue(m.boundary_complete(lo + S(first), hi + S(last), lo, hi, TOL), (first, last))
        # A read 30 s or more after the boundary is a missed boundary, not a boundary read.
        self.assertFalse(m.boundary_complete(lo + S(30), hi, lo, hi, TOL))
        self.assertFalse(m.boundary_complete(lo, hi + S(30), lo, hi, TOL))
        # A read before the boundary belongs to the previous hour.
        self.assertFalse(m.boundary_complete(lo - S(1), hi, lo, hi, TOL))
        self.assertFalse(m.boundary_complete(lo, hi - S(1), lo, hi, TOL))
        self.assertFalse(m.boundary_complete(None, hi, lo, hi, TOL))

    def test_profile_reading_reports_offsets(self):
        lo = datetime(2026, 12, 27, 18); hi = lo + timedelta(hours=1)
        reading = m.profile_reading(counter(lo, hi, 1.25, 5.076217, 0.186206), lo, hi, TOL)
        self.assertEqual(reading["status"], "full")
        self.assertEqual(reading["boundary_offsets_seconds"], [5.076, 0.186])
        exact = m.profile_reading(counter(lo, hi, 1.25, 5.076217, 0.186206), lo, hi)
        self.assertEqual(exact["status"], "partial")
        self.assertNotIn("boundary_offsets_seconds", exact)


class SqlTests(unittest.TestCase):
    def render(self, call):
        from pymysql.connections import Connection
        conn = Connection(defer_connect=True, charset="utf8mb4")
        conn.server_status = 0
        with patch.object(m, "rows", return_value=[]) as read:
            call()
            sql, args = read.call_args.args
        return conn.cursor().mogrify(sql, args), args

    def test_default_sql_text_is_unchanged(self):
        self.assertEqual(m.hourly_boundary_sql(None), ("(c.previous_hour=1 AND us>0 AND MOD(us,3600000000)=0)", 0))

    def test_hourly_sql_shares_reads_within_tolerance(self):
        buckets = m.profile_bounds(datetime(2026, 12, 27), "day")
        sql, args = self.render(lambda: m.hourly_counter_rows(7, ["pv_energy_total"], buckets, tolerance=TOL))
        self.assertIn("c.previous_hour=1 AND us>=3600000000 AND MOD(us,3600000000)<30000000", sql)
        self.assertNotIn("MOD(us,3600000000)=0", sql)
        # The scan reaches the boundary read after the last hour, not further.
        self.assertEqual(args[3], buckets[-1][1] + timedelta(microseconds=29999999))
        sql, args = self.render(lambda: m.hourly_counter_batch_rows(
            [(7, ["pv_energy_total"]), (8, ["pv_energy_total"])], buckets, tolerance=TOL))
        self.assertEqual(sql.count("MOD(us,3600000000)<30000000"), 1)
        self.assertEqual(args[3], buckets[-1][1] + timedelta(microseconds=29999999))

    def test_profile_sql_extends_each_window(self):
        buckets = m.profile_bounds(datetime(2026, 12, 1), "month")
        _, args = self.render(lambda: m.profile_counter_rows(7, ["pv_energy_total"], buckets, tolerance=TOL))
        self.assertEqual(args[2], buckets[0][1] + timedelta(microseconds=29999999))
        _, exact = self.render(lambda: m.profile_counter_rows(7, ["pv_energy_total"], buckets))
        self.assertEqual(exact[2], buckets[0][1])

    def test_tolerance_is_bounded(self):
        with self.assertRaises(ValueError):
            m.hourly_boundary_sql(timedelta(minutes=2))


class Day20261227Tests(unittest.TestCase):
    """The 27.12.2026 day as seen on the live archive, both inverters alike."""

    def setUp(self):
        self.buckets = m.profile_bounds(datetime(2026, 12, 27), "day")
        self.devices = [dict(slot_no=i, id=i, device_key=f"deye_inverter_{i}", member_verified=1, transport_verified=1)
                        for i in (1, 2)]
        start = int(self.buckets[0][0].replace(tzinfo=timezone.utc).timestamp())
        self.now = start + 23 * 3600 + 1800
        self.predictions = {(s, start + i * 3600): {"issued_at": start - 6 * 3600, "forecast_kwh": 1.0 if 9 <= i <= 15 else 0.0}
                            for s in (1, 2) for i in range(23)}
        # Kyiv hours: 0 full with offsets; 1 cut at 01:09; 2-13 nothing; 14 from 14:47; 15-22 full.
        offsets = {0: (2.916996, 0.934817), 15: (7.341236, 0.102437), 16: (0.102437, 0.680837),
                   17: (0.680837, 0.326106), 18: (0.326106, 3.089993), 19: (3.089993, 5.076217),
                   20: (5.076217, 0.186206), 21: (0.186206, 3.300229), 22: (3.300229, 1.948527)}
        self.readings = {}
        for slot in (1, 2):
            for i, (lo, hi, *_rest) in enumerate(self.buckets[:23]):
                if i in offsets:
                    self.readings[(slot, i)] = counter(lo, hi, 0.8 if 9 <= i <= 15 else 0, *offsets[i])
                elif i == 1:
                    self.readings[(slot, i)] = dict(counter(lo, hi, 0), last_at=lo + timedelta(minutes=9))
                elif i == 14:
                    self.readings[(slot, i)] = dict(counter(lo, hi, 0.5, 0, 0.1), first_at=lo + timedelta(minutes=47))

    def report(self, tolerance):
        return m.pv_forecast_accuracy_report(self.buckets, self.devices, self.readings, self.predictions, self.now,
                                             diagnostics={"model_basis": "physical_topology", "physical_total_kwp": 23.76},
                                             tolerance=tolerance)

    def test_exact_rule_reproduces_the_empty_block(self):
        r = self.report(None)
        self.assertEqual(r["state"], "no_matched_hours")
        for a in r["arrays"]:
            self.assertEqual(a["unmatched_reasons"], {"missing": 12, "partial": 11})

    def test_tolerant_rule_matches_every_hour_with_boundary_reads(self):
        r = self.report(TOL)
        self.assertEqual(r["state"], "available")
        self.assertEqual(r["boundary_tolerance_seconds"], 30)
        for a in r["arrays"]:
            self.assertEqual(a["matched_hours"], 9)
            # The outage hours stay unmatched, with the outage as the reason.
            self.assertEqual(a["unmatched_reasons"], {"missing": 12, "partial": 2})
            self.assertEqual(a["pairs"][1]["boundary_offsets_seconds"], [7.341, 0.102])
        site = r["site"]
        self.assertEqual(site["method"], "same_issue_hour_boundary_counter_estimate_v2")
        self.assertEqual(site["matched_hours"], 9)
        self.assertEqual(site["excluded"], {"missing_counter_pair": 14})

    def test_resource_comparison_uses_the_same_rule(self):
        start = int(self.buckets[0][0].replace(tzinfo=timezone.utc).timestamp())
        potential = {start + i * 3600: {s: {"poa_wh_m2": 10., "specific_kwh_kwp": .01, "scenario_kwh": .1} for s in (1, 2)}
                     for i in range(24)}
        params = {"arrays": [{"slot": 1, "kwp": 11.88}, {"slot": 2, "kwp": 11.88}], "thermal": False}
        cutoff = self.buckets[23][0]
        exact = m.pv_resource_comparison(self.buckets, self.devices, self.readings, potential, params, cutoff=cutoff)
        tolerant = m.pv_resource_comparison(self.buckets, self.devices, self.readings, potential, params,
                                            cutoff=cutoff, tolerance=TOL)
        self.assertEqual(exact["state"], "no_matched_intervals")
        self.assertEqual(tolerant["state"], "available")
        self.assertEqual([a["matched"]["hours"] for a in tolerant["arrays"]], [9, 9])
        self.assertEqual(tolerant["boundary_tolerance_seconds"], 30)


if __name__ == "__main__":
    unittest.main()
