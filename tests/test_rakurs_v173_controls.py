"""Reject plausible but mismatched browser evidence without contacting a site."""
import unittest

from manual_rakurs_v173_controls import POWER, SCOPES, history_parity, rollup_parity, check_axis, micros, PLOTS, timing_summary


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

    def test_aligned_clipped_edges_and_internal_split(self):
        start="2026-12-08T00:00:04Z"
        end="2026-12-08T00:05:02Z"
        def part(a,b):
            row=[a,b,None,None,"full"]+[None]*22
            for index,val in zip((7,10,13,16,19),(1,-2,0,None,53)):
                row[index]=val
            return dict(first=a,last=b,history_grid="utc5_clipped_v1",source_signature="a"*64,
                        bucket_format="common-compact-v1",buckets=[row])
        lines={k:[[148000000,v],[297000000,v]] for k,v in zip(PLOTS,(1,-2,0,None,53))}
        def verify(split):
            return check_axis([part(start,split),part(split,end)],micros(start),micros(end),lines)
        self.assertEqual(verify(self.end),dict(chunks=2,buckets=2,series=5,missing=2,zeros=2))
        with self.assertRaisesRegex(ValueError,"split"):
            verify("2026-12-08T00:04:59Z")
        lines["soc"][0][1]=54
        with self.assertRaisesRegex(ValueError,"soc"):
            verify(self.end)

    def test_chart_clock_uses_wall_time_and_counts_gaps_once(self):
        result=timing_summary(50,400,[[210,300],[70,200],[80,155],[220,310]])
        self.assertEqual(result,dict(total_ms=350,resources=4,before_history_ms=20,
                                     history_span_ms=240,idle_in_span_ms=10,after_history_ms=90))
        self.assertEqual(timing_summary(50,400,[]),dict(total_ms=350,resources=0))
        with self.assertRaises(ValueError):
            timing_summary(50,400,[[5,60]])
