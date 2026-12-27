"""Second audit (B13, B18, B20-B25): reproduced defects stay fixed."""
from datetime import datetime, timedelta
from decimal import Decimal as D
import random
import unittest
from unittest import mock

from deploy.rakurs.standalone import counter_estimates as ce
from deploy.rakurs.standalone.counter_calendar import hourly_branch_report
from deploy.rakurs.standalone.temporal_alignment import counter_intervals

T0 = datetime(2026, 12, 1)


def rows(seconds, quality="good", revision="r"):
    return [{"observed_at_utc": T0 + timedelta(seconds=s), "value_decimal": D(s) / 10, "quality": quality,
             "archive_evidence_state": "recorded", "mapping_revision": revision, "unit": "kWh"} for s in seconds]


def estimate(rs):
    points = [(r["observed_at_utc"], r["value_decimal"], r["mapping_revision"]) for r in rs]
    buckets = [(T0 + timedelta(minutes=m), T0 + timedelta(minutes=m + 1)) for m in range(4)]
    return [(b["state"], b["covered_seconds"], b["covered_kwh"])
            for b in counter_intervals(points, buckets, T0 + timedelta(minutes=10))]


class DuplicateTimestampCompactionTest(unittest.TestCase):
    def test_audit_example_keeps_the_covered_energy(self):
        series = rows([0, 10, 20, 20, 30, 40, 50, 60])
        self.assertEqual(estimate(series)[0], ("partial", 40.0, D(4)))
        self.assertEqual(estimate(ce.compact_boundary_rows(series)), estimate(series))

    def test_random_streams_with_ties_and_barriers_give_the_same_estimate(self):
        for seed in range(300):
            rng = random.Random(seed)
            seconds, t = [], 0
            for _ in range(rng.randint(3, 40)):
                t += rng.choice((0, 0, 5, 10, 10, 20))
                seconds.append(t)
            series = rows(seconds)
            for r in series:
                if rng.random() < .08:
                    r["quality"] = "bad"
                if rng.random() < .05:
                    r["mapping_revision"] = "other"
            self.assertEqual(estimate(ce.compact_boundary_rows(series)), estimate(series), seed)


class BranchComparisonTest(unittest.TestCase):
    def report(self, state="available"):
        hour = lambda h: {"start": T0 + timedelta(hours=h), "end": T0 + timedelta(hours=h + 1), "local_key": str(h),
                          "common": {"matched_hours": 1, "channels": {k: D(1) for k in ce.COUNTERS[1:]} | {"pv": D(1)}}}
        return {"counter_scope": "branch_gross_sum", "state": state, "date": "2026-12-01",
                "buckets": [hour(h) for h in range(3)], "summary": {}}

    def test_failed_previous_day_keeps_the_current_day(self):
        for previous in (self.report("sample_limit"), self.report("unavailable")):
            out = hourly_branch_report(self.report(), previous)
            self.assertEqual(out["state"], "available")
            self.assertEqual(len(out["hours"]), 3)
            self.assertEqual((out["comparison_state"], out["comparison_reason"]), ("unavailable", previous["state"]))
            self.assertTrue(all(not h["comparison"] for h in out["hours"]))

    def test_unreadable_previous_day_is_a_comparison_state(self):
        out = hourly_branch_report(self.report(), None, "comparison_read_unavailable")
        self.assertEqual(len(out["hours"]), 3)
        self.assertEqual(out["comparison_state"], "unavailable")

    def test_working_comparison_is_unchanged(self):
        out = hourly_branch_report(self.report(), self.report())
        self.assertEqual(out["comparison_state"], "available")
        self.assertTrue(all(h["comparison"] for h in out["hours"]))
        self.assertEqual(hourly_branch_report(self.report())["comparison_state"], "not_requested")


class ElapsedCoverageTest(unittest.TestCase):
    def test_branch_balance_judges_only_elapsed_intervals(self):
        cutoff = T0 + timedelta(hours=12)
        done = {"state": "exact", "value": D(1), "covered_seconds": 3600}
        future = {"state": "future", "value": None, "covered_seconds": 0}
        buckets = []
        for h in range(24):
            ch = done if h < 12 else future
            buckets.append({"start": T0 + timedelta(hours=h), "end": T0 + timedelta(hours=h + 1),
                            "channels": {k: dict(ch) for k in ("pv1", "pv2", *ce.COUNTERS[1:])}})
        out = ce.balance({"cutoff_utc": cutoff, "errors": [], "buckets": buckets})["summary"]
        self.assertEqual((out["expected_intervals"], out["matched_intervals"], out["coverage_pct"]), (12, 12, 100.0))
        self.assertEqual((out["calendar_intervals"], out["future_intervals"], out["ongoing_intervals"]), (24, 12, 0))


class ValidityAndPowerFactorTest(unittest.TestCase):
    def test_archive_and_live_agree_on_an_impossible_frequency(self):
        from deploy.rakurs.standalone.common_load_profile import voltage_state
        values = {"p3_0162": D(230), "p3_0163": D(230), "p3_0164": D(230), "p3_0169": D(80)}
        self.assertEqual(voltage_state(values), "unknown")
        self.assertEqual(voltage_state({**values, "p3_0169": D(50)}), "normal_window")

    def test_total_pf_uses_the_tolerance_of_its_phases(self):
        from deploy.rakurs.standalone.archive_integrity import phase_vector_values
        row = {"hz": 50}
        for n in range(3):
            row.update({f"u{n}": 100, f"i{n}": 1, f"p{n}": 100.4})
        phases, total = phase_vector_values(row, None, "output")
        self.assertEqual([p["pf"] for p in phases], [1, 1, 1])
        self.assertEqual(total["pf"], 1)
        row.update({"p0": 130, "p1": 130, "p2": 130})
        phases, total = phase_vector_values(row, None, "output")
        self.assertIsNone(total["pf"])


class HourlyEnergyHandlerTest(unittest.TestCase):
    def test_unverified_pair_is_unavailable_not_a_server_error(self):
        from deploy.rakurs.standalone import app as web, grid_load_blueprint as g
        with mock.patch.object(web, "parallel_registered_devices", return_value=[]):
            with web.app.test_request_context("/x?day=2026-12-10&method=branch-calendar-v1"):
                response = g.hourly_balance()
        self.assertEqual(response.get_json()["state"], "unavailable")
        self.assertEqual(response.get_json()["reason"], "physical_pair_not_verified")


class FakeCursor:
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def execute(self, *a, **k): pass
    def fetchall(self): return []


class FakeDb:
    def cursor(self): return FakeCursor()
    def rollback(self): pass
    def close(self): pass


class LoadProfileReferencesTest(unittest.TestCase):
    def test_failing_references_keep_the_main_profile(self):
        from datetime import date
        from deploy.rakurs.standalone import common_load_profile as c
        lo = T0
        buckets = [{"start": lo + timedelta(minutes=5 * i), "end": lo + timedelta(minutes=5 * i + 5), "state": "full",
                    "channels": {"load": {"mean_kw": D(3)}}} for i in range(6)]
        history = {"state": "available", "buckets": buckets, "source_signature": "s" * 64, "source_cutoff_utc": lo + timedelta(days=1)}
        for error in (TimeoutError("budget"), ValueError("bad")):
            with mock.patch.object(c, "profile_history", return_value=history), \
                 mock.patch("deploy.rakurs.standalone.energy_rollup_store.read_records", side_effect=error), \
                 mock.patch("deploy.rakurs.standalone.energy_period_rollup.utc_midnight", side_effect=lambda d: datetime(d.year, d.month, d.day)):
                report = c.load_profile(FakeDb, [], date(2026, 12, 1))
            self.assertEqual(report["references_state"], "unavailable")
            self.assertEqual(len(report["frames"]), 6)
            self.assertEqual(report["band"], [])


if __name__ == "__main__":
    unittest.main()
