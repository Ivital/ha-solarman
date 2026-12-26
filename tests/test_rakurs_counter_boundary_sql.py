"""The single-window boundary query must keep exactly the rows of the former four-window query."""
import random
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import counter_estimates as ce  # noqa: E402

BASE = ("SELECT observed_at_utc,value_decimal,unit,quality,mapping_revision,archive_evidence_state FROM samples")


def minute_of(column):
    return ("((CAST(strftime('%s',"+column+") AS INTEGER)-CAST(strftime('%s','2000-01-01 00:00:00') AS INTEGER))/60)")


def reference_sql(base):
    """The previous implementation, kept verbatim as the oracle."""
    m = minute_of("observed_at_utc")
    return (
        "WITH base AS ("+base+"), ordered AS ("
        "SELECT base.*,"
        "LAG(value_decimal) OVER (ORDER BY observed_at_utc) AS prev_value,"
        "LEAD(value_decimal) OVER (ORDER BY observed_at_utc) AS next_value,"
        "LAG(quality) OVER (ORDER BY observed_at_utc) AS prev_quality,"
        "LEAD(quality) OVER (ORDER BY observed_at_utc) AS next_quality,"
        "LAG(archive_evidence_state) OVER (ORDER BY observed_at_utc) AS prev_evidence,"
        "LEAD(archive_evidence_state) OVER (ORDER BY observed_at_utc) AS next_evidence,"
        "LAG(mapping_revision) OVER (ORDER BY observed_at_utc) AS prev_revision,"
        "LEAD(mapping_revision) OVER (ORDER BY observed_at_utc) AS next_revision,"
        "COUNT(*) OVER (PARTITION BY observed_at_utc) AS timestamp_count,"
        "ROW_NUMBER() OVER (PARTITION BY "+m+" ORDER BY observed_at_utc) AS minute_first,"
        "ROW_NUMBER() OVER (PARTITION BY "+m+" ORDER BY observed_at_utc DESC) AS minute_last FROM base),"
        "marked AS (SELECT ordered.* FROM ordered WHERE minute_first=1 OR minute_last=1 "
        "OR timestamp_count>1 "
        "OR quality<>'good' OR archive_evidence_state<>'recorded' OR value_decimal IS NULL OR mapping_revision IS NULL "
        "OR prev_quality<>'good' OR prev_evidence<>'recorded' OR prev_value IS NULL OR prev_revision IS NULL "
        "OR next_quality<>'good' OR next_evidence<>'recorded' OR next_value IS NULL OR next_revision IS NULL "
        "OR (prev_revision IS NOT NULL AND mapping_revision<>prev_revision) "
        "OR (next_revision IS NOT NULL AND mapping_revision<>next_revision) "
        "OR (prev_value IS NOT NULL AND value_decimal<prev_value) "
        "OR (next_value IS NOT NULL AND next_value<value_decimal)) "
        "SELECT observed_at_utc,value_decimal,unit,quality,mapping_revision,archive_evidence_state "
        "FROM marked ORDER BY observed_at_utc LIMIT ?")


def series(rng, n):
    """Dense 10-20 s counters with resets, duplicates, bad rows and mapping changes."""
    t = datetime(2026, 12, 1, 0, 0, 0)
    value = 1000.0
    revision = "a"
    rows = []
    for _ in range(n):
        t += timedelta(seconds=rng.choice((10, 11, 12, 15, 20, 55, 130)))
        value += rng.choice((0, 0, 0.1, 0.2))
        if rng.random() < 0.01:
            value -= 5
        if rng.random() < 0.01:
            revision = rng.choice("abc")
        quality = "good" if rng.random() > 0.02 else "bad"
        evidence = "recorded" if rng.random() > 0.02 else "missing_or_mismatched"
        v = None if rng.random() < 0.01 else round(value, 1)
        rows.append((t.strftime("%Y-%m-%d %H:%M:%S"), v, "kWh", quality, revision, evidence))
        if rng.random() < 0.01:  # tied timestamp
            rows.append((t.strftime("%Y-%m-%d %H:%M:%S"), v, "kWh", quality, revision, evidence))
    return rows


class BoundarySqlTest(unittest.TestCase):
    def run_sql(self, db, sql, limit):
        return db.execute(sql, (limit,)).fetchall()

    def test_new_query_matches_reference_rows(self):
        head, tail = ce._boundary_rows_sql(BASE, minute_of).rsplit("%s", 1)  # the last placeholder is the LIMIT
        new_sql = head + "?" + tail
        for seed in range(12):
            rng = random.Random(seed)
            rows = series(rng, 1500)
            db = sqlite3.connect(":memory:")
            db.execute("CREATE TABLE samples (observed_at_utc TEXT,value_decimal REAL,unit TEXT,quality TEXT,mapping_revision TEXT,archive_evidence_state TEXT)")
            db.executemany("INSERT INTO samples VALUES (?,?,?,?,?,?)", rows)
            expected = self.run_sql(db, reference_sql(BASE), 10**6)
            got = self.run_sql(db, new_sql, 10**6)
            self.assertEqual(sorted(map(repr, expected)), sorted(map(repr, got)), "seed %d" % seed)
            self.assertLess(len(got), len(rows))

    def test_production_query_uses_one_window_ordering(self):
        sql = ce.joined_counter_boundary_rows_sql()
        self.assertEqual(sql.count("PARTITION BY"), 0)
        self.assertIn("TIMESTAMPDIFF(MINUTE", sql)
        self.assertEqual(sql.count("%s"), 5)  # device, range start, range end, signal key, row limit


if __name__ == "__main__":
    unittest.main()
