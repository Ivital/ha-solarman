from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone.energy_integral_audit import query_common_points, MAX_POWER_GAP, MAX_COMMON_ROWS
from standalone.energy_common_window import KEYS, COVERAGE_METHOD, common_report
from standalone.common_power_history import build_history
from standalone.energy_net_analytics import COVERAGE_METHOD as REPORT_METHOD

T = datetime(2026, 12, 6, 12)
GAP = timedelta(seconds=MAX_POWER_GAP)


def at(n):
    return T + timedelta(seconds=n)


def streams(last=330):
    values = {"pv": D(2), "load": D(3), "battery": D(-1), "grid": D(2)}
    return {k: [(at(t), values[k[1]]) for t in range(0, last+1, 30)]
            for k in KEYS}


class HistoryBoundaryTests(unittest.TestCase):
    def test_query_bounds_for_historical_and_live_windows(self):
        for cutoff, expected in ((at(900), at(310)+GAP),
                                 (at(320), at(320)), (at(310), at(310))):
            with patch("standalone.energy_integral_audit.query_points") as read:
                query_common_points(None, {}, T, at(310), cutoff)
                read.assert_called_once_with(None, {}, T-GAP, expected, max_rows=MAX_COMMON_ROWS)

    def test_real_bracket_recovers_only_requested_interval(self):
        data = streams()
        clipped = {k: [(t, v) for t, v in s if t <= at(310)]
                   for k, s in data.items()}
        old = build_history(clipped, T, at(310))
        new = build_history(data, T, at(310))
        report = common_report(data, T, at(310), include_hours=False)
        self.assertEqual(old["covered_seconds"], 300)
        self.assertEqual(new["covered_seconds"], 310)
        self.assertEqual(new["last"], at(310))
        self.assertEqual(new["buckets"][-1]["end"], at(310))
        self.assertEqual(new["covered_seconds"], report["covered_seconds"])
        for ch in ("pv", "load", "battery", "grid"):
            for direction in ("positive_kwh", "negative_kwh"):
                actual = sum((b["channels"][ch][direction] or D(0)
                              for b in new["buckets"]), D(0))
                self.assertAlmostEqual(actual, report["net"][ch][direction], places=20)
        self.assertEqual(new["method"], report["method"])
        self.assertEqual(new["method"], REPORT_METHOD)
        self.assertEqual(new["method"], COVERAGE_METHOD)
        self.assertTrue(COVERAGE_METHOD.endswith("_bracket_v2"))

    def test_long_gap_does_not_become_valid(self):
        data = streams(300)
        for k in KEYS:
            data[k].append((at(421), data[k][-1][1]))
        result = build_history(data, T, at(310))
        self.assertEqual(result["covered_seconds"], 300)
        self.assertIsNone(result["buckets"][-1]["channels"]["load"]["mean_kw"])

    def test_no_future_sample_no_extrapolation(self):
        result = build_history(streams(300), T, at(310))
        self.assertEqual(result["excluded_seconds"], 10)
        self.assertFalse(result["aggregation_verified"])
        self.assertFalse(result["physical_loss_verified"])


if __name__ == "__main__":
    unittest.main()
