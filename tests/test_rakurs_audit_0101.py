"""Audit of 01.01.2027: hourly windows, night residual baseline, API errors."""
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import app as m

TOL = m.COUNTER_BOUNDARY_TOLERANCE
S = lambda seconds: timedelta(seconds=seconds)
LO = datetime(2027, 1, 1, 3)
HI = LO + timedelta(hours=1)


class CounterWindowStateTests(unittest.TestCase):
    def test_live_offsets_are_full_with_tolerance(self):
        # Live archive: the first record a few seconds after :00, the last
        # boundary read a few seconds after the next :00.
        windows = ((LO + S(4.2), HI + S(3.9)), (LO + S(1.1), HI + S(7.5)))
        self.assertEqual(m.counter_windows_state(windows, LO, HI, TOL), "full")
        self.assertEqual(m.counter_windows_state(windows, LO, HI), "unaligned")

    def test_short_window_is_partial_and_missing_is_unaligned(self):
        self.assertEqual(m.counter_windows_state(((LO + S(4), HI - S(600)),), LO, HI, TOL), "partial")
        self.assertEqual(m.counter_windows_state(((LO + S(4), HI), None), LO, HI, TOL), "unaligned")
        self.assertEqual(m.counter_windows_state((), LO, HI, TOL), "unaligned")

    def test_windows_beyond_tolerance_are_unaligned(self):
        self.assertEqual(m.counter_windows_state(((LO + S(4), HI + S(45)),), LO, HI, TOL), "unaligned")
        self.assertEqual(m.counter_windows_state(((LO + S(1), HI - S(900)), (LO + S(1), HI - S(60))), LO, HI, TOL), "unaligned")

    def test_exact_rule_is_unchanged_without_tolerance(self):
        self.assertEqual(m.counter_windows_state(((LO, HI),), LO, HI), "full")
        self.assertEqual(m.counter_windows_state(((LO, HI - S(60)),), LO, HI), "partial")
        self.assertEqual(m.counter_windows_span(((LO + S(2), HI), (LO + S(1), HI + S(3)))), (LO + S(1), HI + S(3)))


class NightBaselineTests(unittest.TestCase):
    def setUp(self):
        m._NIGHT_RESIDUAL_CACHE.clear()

    @staticmethod
    def report(residuals, pv=0):
        buckets = []
        for r in residuals:
            buckets.append({"state": "full", "balance": {"residual_kwh": D(str(r))},
                            "channels": {"pv1": {"value": D(str(pv))}, "pv2": {"value": D(0)}}})
        buckets.append({"state": "partial", "balance": {"residual_kwh": D("9")},
                        "channels": {"pv1": {"value": D(0)}, "pv2": {"value": D(0)}}})
        return {"buckets": buckets}

    def test_median_of_full_night_hours(self):
        reports = [self.report([.36, .37, .35]), self.report([.38], pv=1.2)] + [self.report([.34, .36])] * 5
        with patch.object(m, "build_energy_profile", return_value={}) as profile, \
                patch.object(m, "balance_report", side_effect=reports):
            result = m.night_residual_baseline(date(2027, 1, 2))
        self.assertEqual(result["state"], "available")
        self.assertEqual(result["hours"], 13)
        self.assertEqual(result["baseline_kw"], D("0.36"))
        self.assertFalse(result["physical_loss_verified"])
        self.assertEqual([d["date"] for d in result["days"]][0], "2026-12-26")
        self.assertEqual(profile.call_count, 7)
        self.assertEqual(profile.call_args.kwargs, {"compare_shared": False, "hourly": True})

    def test_completed_days_are_cached(self):
        with patch.object(m, "build_energy_profile", return_value={}), \
                patch.object(m, "balance_report", side_effect=[self.report([.36])] * 7):
            m.night_residual_baseline(date(2027, 1, 2))
        with patch.object(m, "build_energy_profile") as again, \
                patch.object(m, "balance_report", side_effect=[self.report([.36])]):
            result = m.night_residual_baseline(date(2027, 1, 3))
        self.assertEqual(again.call_count, 1)
        self.assertEqual(result["hours"], 7)

    def test_short_history_gives_no_baseline(self):
        with patch.object(m, "build_energy_profile", return_value={}), \
                patch.object(m, "balance_report", side_effect=[self.report([.36])] + [self.report([])] * 6):
            result = m.night_residual_baseline(date(2027, 1, 2))
        self.assertEqual(result["state"], "insufficient_history")
        self.assertIsNone(result["baseline_kw"])


class ApiErrorTests(unittest.TestCase):
    def test_api_errors_are_json_and_pages_keep_html(self):
        from werkzeug.exceptions import BadRequest
        error = BadRequest(description="Некоректна дата")
        with m.app.test_request_context("/api/v1/energy/balance"):
            response = m.api_http_error(error)
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.is_json)
        self.assertEqual(response.get_json()["description"], "Некоректна дата")
        with m.app.test_request_context("/deye"):
            self.assertIs(m.api_http_error(error), error)


class ModbusValueLabelTests(unittest.TestCase):
    def test_select_and_switch_values_are_named(self):
        self.assertEqual(m.modbus_value_label("p3_0059", {"value_text": "0002"}), "Без експорту за CT")
        self.assertEqual(m.modbus_value_label("p3_0058", {"value_text": None, "value_decimal": D("0")}), "Спершу АКБ")
        self.assertEqual(m.modbus_value_label("p3_0048", {"value_text": "0001"}), "Увімкнено")
        self.assertEqual(m.modbus_value_label("p3_0055", {"value_text": "0001"}), "230/398 В")

    def test_unknown_or_fractional_values_stay_raw(self):
        self.assertIsNone(m.modbus_value_label("p3_0059", {"value_text": "0009"}))
        self.assertIsNone(m.modbus_value_label("p3_0058", {"value_text": None, "value_decimal": D("0.5")}))
        self.assertIsNone(m.modbus_value_label("p3_0021", {"value_text": None, "value_decimal": D("600")}))
        self.assertIsNone(m.modbus_value_label("p3_0059", {"value_text": "abc-x"}))

    def test_annotation_adds_labels_without_touching_values(self):
        rows = [{"field_key": "p3_0059", "group_name": "Work Mode", "field_name": "Work Mode",
                 "value_text": "0002", "coverage_state": "recorded", "unit": None},
                {"field_key": "p3_0200", "group_name": "Settings", "field_name": "Temp comp",
                 "value_decimal": D("0"), "coverage_state": "recorded", "unit": "mV/*C"}]
        m.annotate_modbus_availability(rows, {})
        self.assertEqual(rows[0]["value_label_uk"], "Без експорту за CT")
        self.assertEqual(rows[0]["value_text"], "0002")
        self.assertEqual(rows[1]["unit_uk"], "мВ/°C")
        self.assertEqual(rows[1]["unit"], "mV/*C")


if __name__ == "__main__":
    unittest.main()
