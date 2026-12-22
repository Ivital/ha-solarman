"""Regression tests for asynchronously captured paired External CT reports."""
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/rakurs"))
from standalone.common_load_profile import CT_FIELDS, paired_ct_signed_report


class PairedCtTests(unittest.TestCase):
    def setUp(self):
        self.lo = datetime(2026, 12, 22, 19)
        self.hi = self.lo + timedelta(seconds=60)
        self.records = {1: [], 2: []}

    def frame(self, slot, seconds, batch, values=(10, -2, 0, 8), *, omit=None, frame=None):
        frame_id = frame if frame is not None else slot * 100000 + int(seconds * 1000)
        uid = f"v100p_{batch:032x}_0{slot}"
        for key, value in zip(CT_FIELDS, values):
            if key == omit:
                continue
            self.records[slot].append(dict(frame_id=frame_id,
                at_utc=self.lo + timedelta(seconds=seconds), field_key=key,
                unit="W", value_decimal=value, poll_uid=uid))

    def report(self, as_of=None):
        return paired_ct_signed_report(self.records[1], self.records[2],
                                       self.lo, self.hi, as_of or self.hi)

    def test_pairs_same_batch_with_distinct_times_and_signed_values(self):
        self.frame(1, 0, 1, (100, -30, 0, 70))
        self.frame(2, .65, 1, (20, -5, 0, 15))
        self.frame(1, 10, 2, (90, -20, 10, 80))
        self.frame(2, 10.6, 2, (10, -10, 0, 0))
        self.frame(1, 20, 3, (0, 0, 0, 0))
        self.frame(2, 20.7, 3, (0, 0, 0, 0))
        r = self.report()
        self.assertEqual(r["state"], "available")
        self.assertEqual(r["accepted_frames"], 3)
        self.assertEqual(r["rejected_timestamps"], 0)
        self.assertEqual(r["supported_seconds"], Decimal("20.05"))
        self.assertEqual(r["phases"]["L1"]["max_w"], 120)
        self.assertEqual(r["phases"]["L2"]["min_w"], -35)
        self.assertEqual(r["phases"]["total"]["max_w"], 85)
        self.assertEqual(r["phases"]["L1"]["endpoint_seconds"]["transition"], Decimal("10.1"))
        self.assertEqual(r["pair_time"], "later_observation")
        self.assertFalse(r["physical_direction_verified"])

    def test_mismatched_batch_does_not_pair_even_at_same_timestamp(self):
        self.frame(1, 0, 1)
        self.frame(2, 0, 2)
        r = self.report()
        self.assertEqual(r["state"], "unavailable")
        self.assertEqual(r["accepted_frames"], 0)
        self.assertEqual(r["supported_seconds"], 0)

    def test_too_large_skew_missing_sample_and_duplicate_batch_are_barriers(self):
        self.frame(1, 0, 1)
        self.frame(2, .5, 1)
        self.frame(1, 10, 2)
        self.frame(2, 12.001, 2)
        self.frame(1, 20, 3)
        self.frame(2, 20.5, 3)
        self.frame(1, 30, 4, omit=next(iter(CT_FIELDS)))
        self.frame(2, 30.5, 4)
        self.frame(1, 40, 5)
        self.frame(2, 40.5, 5)
        self.frame(1, 50, 6)
        self.frame(1, 51, 6)
        self.frame(2, 50.5, 6)
        r = self.report()
        self.assertEqual(r["accepted_frames"], 3)
        self.assertGreater(r["rejected_timestamps"], 0)
        self.assertEqual(r["supported_seconds"], 0)
        self.assertEqual(r["unsupported_seconds"], 60)

    def test_future_partner_is_not_used_and_exact_two_second_skew_is_allowed(self):
        self.frame(1, 0, 1)
        self.frame(2, 2, 1)
        self.frame(1, 10, 2)
        self.frame(2, 11, 2)
        r = self.report(self.lo + timedelta(seconds=10.5))
        self.assertEqual(r["accepted_frames"], 1)
        self.assertEqual(r["supported_seconds"], 0)
        self.assertEqual(r["rejected_timestamps"], 1)


if __name__ == "__main__":
    unittest.main()
