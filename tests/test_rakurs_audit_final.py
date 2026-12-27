"""Final audit batch: B14, B16, B17, B19, B24, CLI refresh limits, BMS cell-data reason."""
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import app as web, counter_estimates as ce, daily_report_cache as cache
from standalone import temporal_alignment as ta, counter_boundary_ledger as cbl
from standalone.common_power_history import build_history, office_load_window
from standalone.common_load_profile import hourly_profile

T0 = datetime(2026, 12, 1)
A, B = "a" * 64, "b" * 64


class B14StrictQualificationTest(unittest.TestCase):
    def test_allowed_same_rule_revision_change_is_not_a_barrier(self):
        # 61 readings in an hour, +0.1 kWh/min, an approved same-rule revision after 30 min.
        rows = [{"observed_at_utc": T0 + timedelta(minutes=m), "value_decimal": D(m) / 10, "unit": "kWh",
                 "quality": "good", "archive_evidence_state": "recorded", "mapping_revision": A if m < 30 else B}
                for m in range(61)]
        bucket = [(T0, T0 + timedelta(hours=1))]
        weak = [(r["observed_at_utc"], r["value_decimal"], r["mapping_revision"]) for r in rows]
        self.assertEqual(ta.counter_intervals(weak, bucket, T0 + timedelta(hours=2))[0]["state"], "partial")
        strict = ce.site_counter_continuity_points(rows, (A, B))
        result = ta.counter_intervals(strict, bucket, T0 + timedelta(hours=2))[0]
        self.assertEqual((result["state"], result["value"]), ("exact", D(6)))
        # A revision outside the commissioned family stays a barrier.
        self.assertIn("invalid", ta.counter_intervals(ce.site_counter_continuity_points(rows, (A,)), bucket,
                                                      T0 + timedelta(hours=2))[0]["reasons"])


class B16OfficeLoadTest(unittest.TestCase):
    def stream(self, kw):
        return [(T0 + timedelta(seconds=s), D(kw)) for s in range(-30, 331, 30)]

    def test_office_load_survives_a_missing_pv_stream(self):
        streams = {(did, ch): self.stream(1) for did in (1, 2) for ch in ("pv", "load", "battery", "grid")}
        streams[(1, "load")], streams[(2, "load")] = self.stream(3), self.stream(7)
        streams[(2, "pv")] = []                                    # only PV №2 is missing
        history = build_history(streams, T0, T0 + timedelta(minutes=5))
        bucket = history["buckets"][0]
        self.assertEqual(bucket["state"], "missing")               # the eight-stream balance is unavailable
        self.assertIsNone(bucket["channels"]["load"]["mean_kw"])
        self.assertEqual(bucket["office_load"]["state"], "full")
        self.assertEqual(bucket["office_load"]["mean_kw"], D(10))  # 3 + 7 kW, not null
        self.assertEqual(office_load_window({}, T0, T0 + timedelta(minutes=5))["state"], "missing")

    def test_hour_profile_uses_the_two_branch_contract(self):
        streams = {(did, ch): [(T0 + timedelta(seconds=s), D(2)) for s in range(-30, 3631, 30)]
                   for did in (1, 2) for ch in ("pv", "load", "battery", "grid")}
        streams[(1, "grid")] = []
        history = build_history(streams, T0, T0 + timedelta(hours=1), utc_grid=True)
        hours = hourly_profile(history)["hours"]
        self.assertEqual(len(hours), 1)
        self.assertEqual(hours[0]["mean_kw"], D(4))


class B17ReplayAwareProfileTest(unittest.TestCase):
    def test_office_profile_passes_the_replay_probe(self):
        from standalone import common_load_profile as clp
        from unittest.mock import MagicMock
        db = MagicMock()
        db.cursor.return_value.__enter__.return_value.fetchone.return_value = {"utc": T0}
        with patch("standalone.history_cache.cached_report", return_value=None) as cached, \
             patch("standalone.common_power_history.load_history", return_value={"buckets": []}):
            clp.profile_history(lambda: db, [], T0 - timedelta(hours=23), T0, "/tmp/none.sqlite")
        self.assertIsNotNone(cached.call_args.kwargs.get("replay_probe"))


class B19LedgerRevisionsTest(unittest.TestCase):
    def test_calendar_ledger_is_keyed_by_revision_families_and_not_by_app_py(self):
        root = Path(cache.__file__).resolve().parent
        names = []
        real = Path.read_bytes

        def spy(self):
            names.append(self.name)
            return real(self)
        cache.ledger_code_signature.cache_clear()
        with patch.object(Path, "read_bytes", spy):
            cache.ledger_code_signature()
        cache.ledger_code_signature.cache_clear()
        self.assertNotIn("app.py", names)
        self.assertIn("counter_calendar.py", names)
        self.assertTrue((root / "counter_calendar.py").exists())

    def test_heatmap_signature_comes_from_commissioned_revisions(self):
        self.assertEqual(cache.heatmap_code_signature(), cache.site_ledger_code())
        with patch.object(cache, "site_ledger_signature", side_effect=ValueError("Unverified physical counter pair")):
            self.assertIsNone(cache.ledger_revisions(None, []))
        with patch.object(cache, "site_ledger_signature", return_value=("s" * 64, None)):
            self.assertEqual(cache.ledger_revisions(None, []), "s" * 64)


class CliLimitsTest(unittest.TestCase):
    def test_background_refresh_uses_longer_limits_and_reports_the_mysql_error(self):
        statements = []

        class Cur:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def execute(self, sql, params=()):
                statements.append(sql)
                self.sql = sql
            def fetchone(self): return {"cutoff": T0 + timedelta(days=30)}
            def fetchall(self): return []

        class Db:
            def cursor(self): return Cur()
            def rollback(self): pass
            def close(self): pass

        def factory():
            return Db()
        factory.statement_ms = 10000
        ce.load_estimates(factory, None, [{"slot_no": 1, "id": 1}], ((1, "load_energy_total"),),
                          ((T0, T0 + timedelta(hours=1)),))
        self.assertIn("SET SESSION MAX_EXECUTION_TIME=10000", statements)
        statements.clear()
        ce.load_estimates(lambda: Db(), None, [{"slot_no": 1, "id": 1}], ((1, "load_energy_total"),),
                          ((T0, T0 + timedelta(hours=1)),))
        self.assertIn("SET SESSION MAX_EXECUTION_TIME=1500", statements)   # web requests unchanged
        import pymysql
        self.assertEqual(cache.error_fields(pymysql.err.OperationalError(3024, "timeout")),
                         {"error": "OperationalError", "mysql_errno": 3024})
        self.assertEqual(cache.error_fields(TimeoutError("budget")), {"error": "TimeoutError"})


class B24RateLimitTest(unittest.TestCase):
    def test_a_physically_impossible_rise_is_a_barrier_and_raw_data_is_untouched(self):
        pts = [(T0, D(100), "r"), (T0 + timedelta(seconds=60), D(1100), "r"), (T0 + timedelta(seconds=120), D("1100.1"), "r")]
        bucket = [(T0, T0 + timedelta(hours=1))]
        plain = ta.counter_intervals(pts, bucket, T0 + timedelta(hours=2))[0]
        bounded = ta.counter_intervals(pts, bucket, T0 + timedelta(hours=2), max_kw=ce.RATE_LIMIT_KW["load_energy_total"])[0]
        self.assertEqual(plain["covered_kwh"], D("1000.1"))         # 60 000 kW average before B24
        self.assertIn("implausible_rate", bounded["reasons"])
        self.assertEqual(bounded["covered_kwh"], D("0.1"))

    def test_a_step_after_a_plateau_is_measured_from_the_last_change(self):
        # Live 21.12.2026: grid import stays for ~10 min, then +1.0 kWh within 30 s (6 kW, not 120 kW).
        pts = [(T0 + timedelta(seconds=30 * i), D("100.0"), "r") for i in range(20)]
        pts.append((T0 + timedelta(seconds=600), D("101.0"), "r"))
        bucket = [(T0, T0 + timedelta(hours=1))]
        r = ta.counter_intervals(pts, bucket, T0 + timedelta(hours=2), max_kw=ce.RATE_LIMIT_KW["grid_import_total"])[0]
        self.assertNotIn("implausible_rate", r["reasons"])
        self.assertEqual(r["covered_kwh"], D("1.0"))
        # Without the plateau the same step in 30 s is still a barrier.
        fast = [(T0, D("100.0"), "r"), (T0 + timedelta(seconds=30), D("101.5"), "r")]
        self.assertIn("implausible_rate", ta.counter_intervals(fast, bucket, T0 + timedelta(hours=2), max_kw=40)[0]["reasons"])
        h = datetime(2026, 12, 1, 10)
        ledger = cbl.ledger(h, h + timedelta(hours=1), h + timedelta(hours=2),
                            [(h, h, D(100), "r"), (h + timedelta(hours=1), h + timedelta(hours=1), D(102), "r")],
                            [(h + timedelta(seconds=30 * i), D(100), "r") for i in range(1, 20)] +
                            [(h + timedelta(seconds=600), D(101), "r")], max_kw=60)
        self.assertNotIn("implausible_rate", ledger["spans"][0]["reasons"])

    def test_normal_counter_steps_are_never_flagged(self):
        # 20 kW for 30 s is 0.1667 kWh; a 0.1 kWh counter can step by 0.2 on rounding.
        self.assertFalse(ta.implausible_step(D("10.0"), D("10.2"), 30_000_000, 40))
        self.assertFalse(ta.implausible_step(D("10.0"), D("10.5"), 30_000_000, 40))
        self.assertTrue(ta.implausible_step(D("10.0"), D("11.0"), 30_000_000, 40))
        self.assertEqual(ce.RATE_LIMIT_KW["grid_import_total"], 100.0)      # permitted site power
        self.assertEqual(ce.RATE_LIMIT_KW["grid_export_total"], 100.0)
        self.assertEqual(ce.RATE_LIMIT_KW["battery_charge_total"], 21.0)    # 350 A x 60 V
        self.assertEqual(ce.RATE_LIMIT_KW["battery_discharge_total"], 21.0)
        self.assertEqual(set(ce.RATE_LIMIT_KW), set(ce.SITE_COUNTERS))
        self.assertEqual(ce.RATE_LIMIT_KW["pv_energy_total"], 40.0)

    def test_hourly_ledger_blocks_an_impossible_span(self):
        h = datetime(2026, 12, 1, 10)
        result = cbl.ledger(h, h + timedelta(hours=1), h + timedelta(hours=2),
                            [(h, h, D(100), "r"), (h + timedelta(hours=1), h + timedelta(hours=1), D(1200), "r")],
                            [(h + timedelta(minutes=30), D(101), "r"), (h + timedelta(minutes=31), D(1199), "r")],
                            max_kw=40)
        self.assertIn("implausible_rate", result["spans"][0]["reasons"])
        self.assertIsNone(result["spans"][0]["delta_kwh"])


class BmsCellDataReasonTest(unittest.TestCase):
    def test_absent_cell_data_is_reported_separately(self):
        from standalone import battery_blueprint as bb
        url = "/api/v1/bms/history?start=2026-12-27T00:00:00Z&end=2026-12-27T23:00:00Z"
        with web.app.test_request_context(url), \
             patch.object(web, "bms_archive_master", return_value={"id": 1, "device_key": "deye_inverter_1"}), \
             patch.object(web, "one", side_effect=[None, None]):
            data = bb.battery_history().get_json()
        self.assertIsNone(data["peak"])
        self.assertFalse(data["cell_data_present"])
        with web.app.test_request_context(url), \
             patch.object(web, "bms_archive_master", return_value={"id": 1, "device_key": "deye_inverter_1"}), \
             patch.object(web, "one", side_effect=[None, {"present": 1}]):
            self.assertTrue(bb.battery_history().get_json()["cell_data_present"])


if __name__ == "__main__":
    unittest.main()
