"""V148 #10/#11: independent channels and bounded timestamp-preserving pairs."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.temporal_alignment import inverter_comparison_preview

class ComparisonPreviewTests(unittest.TestCase):
    def test_asynchronous_pair_preserves_original_times(self):
        t=datetime(2026,12,9,10,tzinfo=timezone.utc)
        u=t+timedelta(seconds=1,microseconds=432)
        power=t+timedelta(microseconds=500)
        r=inverter_comparison_preview({t:{(1,"inverter_temperature"):Decimal("34")},u:{(2,"inverter_temperature"):Decimal("38")},power:{(1,"pv_power"):Decimal("5")}},("inverter_temperature","output_power","pv_power"))
        self.assertEqual(r["peak"],u)
        self.assertEqual(r["peak_pair"]["slot1_at"],t)
        self.assertEqual(r["peak_pair"]["slot2_at"],u)
        self.assertEqual(r["peak_pair"]["delta_c"],Decimal("4"))
        self.assertAlmostEqual(r["peak_pair"]["skew_seconds"],1.000432)
        self.assertEqual([f["v"][:2] for f in r["frames"]],[[Decimal("34"),None],[None,None],[None,Decimal("38")]])

    def test_over_tolerance_does_not_create_peak(self):
        t=datetime(2026,12,9,10,tzinfo=timezone.utc)
        r=inverter_comparison_preview({t:{(1,"inverter_temperature"):Decimal("34")},t+timedelta(seconds=31):{(2,"inverter_temperature"):Decimal("38")}},("inverter_temperature","output_power","pv_power"))
        self.assertIsNone(r["peak"])
        self.assertIsNone(r["peak_pair"])
        self.assertEqual(r["temperature_pairs"],0)

    def test_tied_nearest_samples_are_not_paired(self):
        t=datetime(2026,12,9,10,tzinfo=timezone.utc)
        r=inverter_comparison_preview({t:{(1,"inverter_temperature"):Decimal("34")},t-timedelta(seconds=1):{(2,"inverter_temperature"):Decimal("38")},t+timedelta(seconds=1):{(2,"inverter_temperature"):Decimal("40")}},("inverter_temperature","output_power","pv_power"))
        self.assertIsNone(r["peak_pair"])

if __name__=="__main__":
    unittest.main()
