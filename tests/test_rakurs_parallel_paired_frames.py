"""Common-axis pairing for the parallel inverter comparison API."""
from datetime import datetime, timedelta
from decimal import Decimal
import unittest

from deploy.rakurs.standalone.parallel_blueprint import _paired_comparison_frames


class ParallelPairedFrames(unittest.TestCase):
    def test_pairs_keep_real_sample_times_and_reject_excess_skew(self):
        start = datetime(2026, 12, 20, 10, 0, 0)
        frames = {}

        def put(offset, slot, key, value):
            stamp = start + timedelta(seconds=offset)
            frames.setdefault(stamp, {})[(slot, key)] = Decimal(str(value))

        put(0, 1, "inverter_temperature", 41)
        put(1, 2, "inverter_temperature", 42)
        put(31, 1, "inverter_temperature", 43)
        put(62, 2, "inverter_temperature", 44)  # 31 s: outside temperature limit

        put(10, 1, "output_power", 2.1)
        put(12, 2, "output_power", 2.2)  # exactly the 2 s power limit
        put(20, 1, "pv_power", 3.1)
        put(23, 2, "pv_power", 3.2)  # 3 s: outside power limit

        result = _paired_comparison_frames(
            frames, ("inverter_temperature", "output_power", "pv_power")
        )
        by_stamp = {row["t"]: row for row in result}

        temperature = by_stamp[start + timedelta(seconds=1)]
        self.assertEqual(temperature["v"][:2], [Decimal("41"), Decimal("42")])
        self.assertEqual(temperature["sample_times"][:2], [start, start + timedelta(seconds=1)])
        self.assertEqual(temperature["pair_skew_seconds"][:2], [1.0, 1.0])

        power = by_stamp[start + timedelta(seconds=12)]
        self.assertEqual(power["v"][2:4], [Decimal("2.1"), Decimal("2.2")])
        self.assertEqual(power["sample_times"][2:4],
                         [start + timedelta(seconds=10), start + timedelta(seconds=12)])
        self.assertEqual(power["pair_skew_seconds"][2:4], [2.0, 2.0])

        self.assertNotIn(start + timedelta(seconds=23), by_stamp)
        self.assertNotIn(start + timedelta(seconds=62), by_stamp)
        self.assertEqual(len(result), 2)


if __name__ == "__main__":
    unittest.main()
