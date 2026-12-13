"""Reject plausible but mismatched browser evidence without contacting a site."""
import unittest

from manual_rakurs_v173_controls import POWER, SCOPES, history_parity, rollup_parity


class MatrixTest(unittest.TestCase):
    def setUp(self):
        self.grid = SCOPES[1]
        self.ident = dict(method="site_common_utc5_barrier_v2", source_signature="a"*64)
        self.start, self.end = "2026-12-08T00:00:00Z", "2026-12-08T00:05:00Z"
        self.export = dict(**self.ident, grid_scope=self.grid, generator_scope="master_only",
                           start_utc=self.start, end_utc=self.end)

    def history(self, missing=False):
        value = None if missing else "0E-9"
        state = "missing" if missing else "full"
        common = dict(state=state, covered_seconds=0 if missing else 300, expected_seconds=300)
        fields = dict(mean_kw=value, covered_min_kw=value, covered_max_kw=value,
                      positive_kwh=value, negative_kwh=value)
        bucket = dict(**common, start=self.start, end=self.end, channels={k: fields for k in POWER})
        report = dict(**self.ident, start=self.start, end=self.end, generator_source="master_only",
                      scenarios={self.grid: dict(grid_source=self.grid, buckets=[bucket])})
        rows = [dict(**self.export, **common, **fields, channel=k, history_origin="raw",
                     snapshot_cutoff_utc="") for k in POWER]
        series = {k: [[150000000, None if missing else 0]] for k in POWER}
        return [report], self.grid, rows, series

    def test_zero_and_gap(self):
        for missing in (False, True):
            args = self.history(missing)
            check = history_parity(*args)
            self.assertEqual(check["missing" if missing else "zeros"], 5)
            args[3]["generator"][0][1] = 0 if missing else None
            with self.assertRaises(ValueError):
                history_parity(*args)

    def test_source_precision_and_duplicate(self):
        for key, value in (("mean_kw", "0.000000001"), ("channel", "load"),
                           ("grid_scope", SCOPES[0]), ("history_origin", "materialized"),
                           ("end_utc", "2026-12-08T00:05:00.000001Z")):
            args = self.history()
            args[2][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                history_parity(*args)
        args = self.history()
        args[3]["pv"][0][0] += 1
        with self.assertRaises(ValueError):
            history_parity(*args)

    def test_daily_coverage_and_rounded_dom(self):
        date = self.start[:10]
        day = dict(date=date, state="estimated", covered_seconds=300, elapsed_seconds=300)
        totals = {k: dict(positive_kwh="0", negative_kwh="0") for k in POWER}
        totals["pv"]["positive_kwh"] = "1.2344"
        base = dict(incoming_kwh="1.2344", outgoing_kwh="0", residual_kwh="1.2344")
        scenario = dict(**day, **base, totals=totals, days=[day])
        payload = dict(**self.ident, period="day", date=date, first=self.start, last=self.end, period_end=self.end,
                       elapsed_seconds=300, scenarios={self.grid: scenario})
        standard = dict(**self.export, period="day", **day)
        channels = ["pv.positive_kwh", "load.positive_kwh"] + [
            k+"."+d+"_kwh" for k in ("battery", "grid", "generator") for d in ("positive", "negative")]
        rows = [dict(**standard, type="total", channel=k,
                     value_kwh=base.get(k, "1.2344" if k=="pv.positive_kwh" else "0"))
                for k in list(base)+channels]
        rows.append(dict(**standard, type="coverage", day_state="estimated", data_end_utc="", snapshot_utc=""))
        labels = [("1,234" if i in (0, 2, 3) else "0")+" кВт·год" for i in range(11)]
        self.assertEqual(rollup_parity(payload, self.grid, rows, labels)["metrics"], 11)
        with self.assertRaises(ValueError):
            rollup_parity(payload, self.grid, rows, labels[::-1])
        rows[-1]["covered_seconds"] = "299"
        with self.assertRaises(ValueError):
            rollup_parity(payload, self.grid, rows, labels)
