import unittest
from manual_rakurs_v173_comparison import parity


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        a, b, mid = ("2026-12-13T10:00:00."+us+"Z" for us in ("000001", "000008", "000004"))
        bucket = [a, b]+[None]*25
        bucket[25] = 0
        self.report = dict(first=a, last=b, history_grid="utc5_clipped_v1", bucket_format="common-compact-v1",
                           buckets=[bucket], branch_channels=["load1","load2","battery1","battery2","grid1","grid2"])
        self.devices = {1:"first", 2:"second"}
        self.lines = {"Deye №1":[[3,0]], "Deye №2":[[3,None]]}
        self.rows = [dict(series=f"Deye №{s}", observed_at_utc=mid, signal_key="grid_power", unit="кВт",
                          value=v, quality=q, source_kind="common_interval_mean", interval_start_utc=a,
                          interval_end_utc=b, device_key=self.devices[s])
                     for s,v,q in [(1,"0","estimated"),(2,"","missing")]]

    def verify(self):
        return parity(self.report, "grid_power", self.devices, self.lines, self.rows)

    def test_zero_gap_clipped_microsecond(self):
        result = self.verify()
        self.assertEqual((result["zeros"], result["missing"], result["rows"]), (1,1,2))

    def test_csv_misattribution_or_corruption(self):
        for delta in [dict(device_key=""), dict(device_key="second"), dict(value=""), dict(series="Deye №2"),
                      dict(source_kind="forecast"), dict(unit="%"), dict(quality="missing"),
                      dict(interval_end_utc=self.report["first"]), dict(observed_at_utc=self.report["last"])]:
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                parity(self.report,"grid_power",self.devices,self.lines,[dict(self.rows[0],**delta), self.rows[1]])
        for rows in [self.rows[:1], self.rows*2, [self.rows[0],dict(self.rows[1],value="0")]]:
            with self.assertRaises(ValueError):
                parity(self.report,"grid_power",self.devices,self.lines,rows)

    def test_swapped_plot_and_ambiguous_snapshot(self):
        self.lines["Deye №1"],self.lines["Deye №2"] = self.lines["Deye №2"],self.lines["Deye №1"]
        with self.assertRaisesRegex(ValueError,"plot mismatch"):
            self.verify()
        self.devices[2] = "first"
        with self.assertRaisesRegex(ValueError,"ambiguous"):
            self.verify()

    def test_forecast_does_not_replace_an_inverter(self):
        self.report["buckets"][0][17] = 0
        rows = [dict(r,signal_key="pv_power") for r in self.rows]
        forecast = dict(rows[0],source_kind="forecast",series="Прогноз PV 1",device_key="")
        def pv(data):
            return parity(self.report,"pv_power",self.devices,self.lines,data)
        self.assertEqual(pv(rows+[forecast])["forecast_rows"],1)
        with self.assertRaises(ValueError):
            pv(rows[:1]+[forecast])
        with self.assertRaises(ValueError):
            pv(rows+[dict(forecast,device_key="first")])
