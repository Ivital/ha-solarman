"""V166 load-profile statistics retain interval semantics and Kyiv DST coverage."""
from datetime import date, timedelta
from decimal import Decimal as D
import unittest

from deploy.rakurs.standalone.common_load_profile import (
    STEP, HOUR, hourly_profile, load_statistics, references,
)
from deploy.rakurs.standalone.energy_period_rollup import utc_midnight


def history(day, rows):
    lo = utc_midnight(day)
    return {"buckets": [
        {"start": lo + i * STEP, "end": lo + (i+1) * STEP,
         "state": state, "channels": {"load": {"mean_kw": value}}}
        for i, (state, value) in enumerate(rows)
    ]}


class LoadStatisticsTests(unittest.TestCase):
    def test_distinct_maxima_and_missing_night_hour(self):
        day = date(2026, 12, 11)
        h = history(day, [("full", D(0))] * 12 +
                    [("full", D(24))] + [("full", D(0))] * 11 +
                    [("full", D(60)), ("partial", None)])
        hours = hourly_profile(h)["hours"]
        s = load_statistics(day, h, hours)
        self.assertEqual(s["peak_5min_kw"], D(60))
        self.assertEqual(s["peak_hour_mean_kw"], D(2))
        self.assertEqual(s["night_median_hour_mean_kw"], D(1))
        self.assertEqual(s["night_complete_hours"], 2)
        self.assertEqual(s["night_calendar_hours"], 6)
        self.assertEqual(s["complete_5min"], 25)
        self.assertFalse(s["instantaneous_peak_verified"])

    def test_zero_is_not_missing(self):
        day = date(2026, 12, 11)
        h = history(day, [("full", D(0))] * 12)
        s = load_statistics(day, h, hourly_profile(h)["hours"])
        self.assertEqual(s["peak_5min_kw"], 0)
        self.assertEqual(s["night_median_hour_mean_kw"], 0)
        h = history(day, [("missing", None)] * 12)
        s = load_statistics(day, h, [])
        self.assertIsNone(s["peak_5min_kw"])
        self.assertIsNone(s["peak_hour_mean_kw"])
        self.assertIsNone(s["night_median_hour_mean_kw"])

    def test_calendar_counts_across_dst(self):
        for day in (date(2026, 3, 29), date(2026, 10, 25)):
            n = (utc_midnight(day + timedelta(days=1))-utc_midnight(day)) // HOUR
            h = history(day, [("full", D(1))] * (12*n))
            result = references(day, h, [])
            self.assertEqual(result["week_coverage"][-1],
                {"day":day.isoformat(), "complete_hours":n, "calendar_hours":n})
            self.assertEqual(result["selected_day_statistics"]["complete_hours"], n)
            self.assertIn(n, (23, 25))

    def test_coverage_denominator_counts_only_ended_hours(self):
        day = date(2026, 12, 11)
        h = history(day, [("full", D(1))] * (12*6))
        # 06:30 Kyiv: six Kyiv hours (00:00-06:00) have ended.
        now = utc_midnight(day) + timedelta(hours=6, minutes=30)
        result = references(day, h, [], now=now)
        self.assertEqual(result["week_coverage"][-1],
            {"day": day.isoformat(), "complete_hours": 6, "calendar_hours": 6})
        # Earlier days are complete calendar days; a future moment before the day gives none.
        self.assertEqual(result["week_coverage"][0]["calendar_hours"], 24)
        early = references(day, history(day, []), [], now=utc_midnight(day) - timedelta(hours=1))
        self.assertEqual(early["week_coverage"][-1]["calendar_hours"], 0)

    def test_repeated_dst_hour_is_marked(self):
        day = date(2026, 10, 25)
        n = (utc_midnight(day + timedelta(days=1))-utc_midnight(day)) // HOUR
        h = history(day, [("full", D(1))] * (12*n))
        now = utc_midnight(day + timedelta(days=2))
        result = references(day, h, [], now=now)
        flagged = [r["hour"] for r in result["hours"] if r.get("repeated")]
        self.assertEqual(flagged, [3])
        self.assertEqual(result["week_coverage"][-1]["calendar_hours"], 25)


if __name__ == "__main__":
    unittest.main()
