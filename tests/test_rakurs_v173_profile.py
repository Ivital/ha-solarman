from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.ops import audit_v173_profile as audit


class ProfileTest(unittest.TestCase):
    def test_projection_exclusions_and_zero(self):
        item = dict(field="p3_0113", slot=2, unit=audit.LAYOUT["p3_0113"][1],
                    stored=0, projection_state="not_projected")
        self.assertEqual(audit.projection_reason(item), "master_only")
        item["slot"] = 1
        self.assertEqual(audit.projection_reason(item), "expected_projection_missing")
        item["stored"] = None
        self.assertEqual(audit.projection_reason(item), "no_numeric_sample")
        item["field"] = "unknown"
        self.assertEqual(audit.projection_reason(item), "outside_paired_layout")

    @patch.object(audit, "emit")
    @patch.object(audit, "field_latest", return_value={})
    def test_slot_separation_and_profile_drift(self, latest, emit):
        m = Mock()
        m.one.return_value = dict(utc=datetime(2026, 12, 13))
        m.rows.return_value = [dict(device_id=i, field_key="x", field_id=1,
            mapping_revision="r", function_code=3, start_address=210,
            word_count=2, rule_json={"word_offsets": [0, 3]}) for i in (1, 2)]
        report = dict(fields=[dict(slot=1, field="x", mapping_revision="r",
            projection_state="PASS", state="PASS", reason="ok")],
            outside_cycle=[dict(slot=2, field="x")], profile_enabled=2, covered_bindings=1)
        audit.inventory(m, report)
        fields = [c.args[1] for c in emit.call_args_list if c.args[0] == "PROFILE_FIELD"]
        self.assertEqual([x["scope"] for x in fields], ["cycle", "outside"])
        self.assertEqual(fields[1]["span"], 4)
        self.assertEqual(fields[1]["latest_status"], "bound_no_record")
        report["fields"][0]["mapping_revision"] = "old"
        with self.assertRaises(ValueError):
            audit.inventory(m, report)

    def test_timeout_bisects_only_the_failed_stage(self):
        t = datetime(2026, 12, 12, 20, 21, 36, 106630)
        for stage in ("stamps", "samples", "evidence"):
            with self.subTest(stage=stage):
                calls = []
                def rows(sql, params):
                    samples = "FROM rakurs_modbus_field_samples" in sql
                    name = "stamps" if "MAX(observed_at_utc)" in sql else "samples" if samples else "evidence"
                    ids = params[1::2]
                    calls.append((name, ids))
                    if stage == name and len(ids) > 1:
                        raise RuntimeError(3024, "statement timeout")
                    if name == "stamps":
                        return [{f"stamp_{j}": t for j in range(len(ids))}]
                    if samples:
                        return [dict(device_id=1, field_id=i, observed_at_utc=t,
                                     value_decimal=0) for i in ids]
                    self.assertEqual(params[2::2], (t,) * len(ids))
                    return [dict(device_id=1, field_id=i, observed_at_utc=t,
                                 evidence_revision="r") for i in ids if i == 2]
                stats = {}
                result = audit.field_latest(Mock(rows=rows), 1, [1, 2], stats=stats)
                self.assertEqual(stats["timeouts"], 1)
                self.assertEqual(len(calls), {"stamps": 7, "samples": 6, "evidence": 5}[stage])
                self.assertEqual(result[1]["value_decimal"], 0)
                self.assertNotIn("evidence_revision", result[1])
                self.assertEqual(result[2]["evidence_revision"], "r")

    def test_retry_bound_and_wrong_timestamp(self):
        m = Mock()
        for code, expected in ((3024, 4), (1142, 1)):
            m.rows.reset_mock()
            m.rows.side_effect = RuntimeError(code)
            with self.assertRaises(RuntimeError):
                audit.field_latest(m, 1, list(range(16)))
            self.assertEqual(m.rows.call_count, expected)
        m.rows.side_effect = [[dict(stamp_0=datetime(2026, 12, 13))]] + [[dict(device_id=1, field_id=3, observed_at_utc=t)]
                              for t in (datetime(2026, 12, 13), datetime(2026, 12, 12))]
        with self.assertRaisesRegex(ValueError, "evidence key"):
            audit.field_latest(m, 1, [3])

    @patch.object(audit, "emit")
    def test_persistent_timeout_keeps_archive_review_and_other_slot(self, emit):
        m = Mock()
        m.one.return_value = dict(utc=datetime(2026, 12, 13))
        bindings = [dict(device_id=i, field_key="x", field_id=1,
            mapping_revision="r", function_code=3, start_address=210,
            word_count=1, rule_json={}) for i in (1, 2)]
        m.rows.side_effect = [bindings, RuntimeError(3024), [dict(stamp_0=None)]]
        report = dict(fields=[dict(slot=1, field="x", mapping_revision="r",
            projection_state="not_projected", state="PASS", reason="ok")],
            outside_cycle=[dict(slot=2, field="x")], profile_enabled=2, covered_bindings=1)
        self.assertFalse(audit.inventory(m, report))
        self.assertEqual([c.args[0] for c in emit.call_args_list],
                         ["REVIEW", "SLOT_INCOMPLETE", "PROFILE_FIELD", "SLOT_SUMMARY",
                          "PROFILE_FIELD", "SLOT_SUMMARY"])
        self.assertEqual(emit.call_args_list[3].args[1]["checked"], 0)
        self.assertEqual(emit.call_args_list[4].args[1]["latest_status"], "bound_no_record")
        self.assertEqual(emit.call_args_list[-1].args[1]["slot"], 2)

    def test_width_retained_across_426_bindings(self):
        for device, size in ((1, 220), (2, 206)):
            calls = []
            def rows(sql, params):
                self.assertIn("MAX(observed_at_utc)", sql)
                self.assertNotIn("UNION", sql)
                self.assertEqual(set(params[::2]), {device})
                ids = params[1::2]
                calls.append(ids)
                if len(ids) > 4:
                    raise RuntimeError(3024)
                return [{f"stamp_{j}": None for j in range(len(ids))}]
            stats = {}
            missing = {}
            ids = list(range(size))
            self.assertEqual(audit.field_latest(Mock(rows=rows), device, ids,
                                               stats=stats, unresolved=missing), {})
            self.assertEqual(stats["timeouts"], 1)
            self.assertEqual(stats["final_batch"], 4)
            self.assertEqual([fid for group in calls[1:] for fid in group], ids)
            self.assertEqual(missing, {})

    def test_one_timeout_preserves_prior_and_later_evidence(self):
        t = datetime(2026, 12, 13)
        def rows(sql, params):
            ids = params[1::2]
            if "MAX(observed_at_utc)" in sql:
                return [{f"stamp_{i}": t for i in range(len(ids))}]
            if "rakurs_decoded_evidence" in sql and 10 in ids:
                raise RuntimeError(3024)
            return [dict(device_id=1, field_id=fid, observed_at_utc=t) for fid in ids]
        missing = {}
        result = audit.field_latest(Mock(rows=rows), 1, list(range(24)), unresolved=missing)
        self.assertEqual(set(result), set(range(24)))
        self.assertEqual(missing, {10: "mysql_3024_exact_evidence"})

    @patch.object(audit, "emit")
    def test_latest_only_and_span_boundaries(self, emit):
        m = Mock()
        m.one.return_value = dict(utc=datetime(2026, 12, 13))
        bindings = [dict(device_id=i, field_key="x", field_id=1, mapping_revision="r",
                         function_code=3, start_address=708, word_count=i, rule_json={})
                    for i in (1, 2)]
        m.rows.side_effect = [bindings, [{"Extra": "Select tables optimized away"}],
                              [{"stamp_0": None}], [{"stamp_0": None}]]
        self.assertTrue(audit.inventory(m, None))
        fields = [c.args[1] for c in emit.call_args_list if c.args[0] == "PROFILE_FIELD"]
        self.assertEqual([row["scope"] for row in fields], ["wide_span", "outside_span"])
        self.assertTrue(all(row["replay"] is None for row in fields))

    def test_budget_never_reports_missing(self):
        m = Mock()
        missing = {}
        audit.field_latest(m, 1, [1, 2], unresolved=missing, deadline=0)
        self.assertEqual(missing, {1: "slot_budget", 2: "slot_budget"})
        m.rows.assert_not_called()
