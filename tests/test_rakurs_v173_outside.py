from datetime import datetime
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.ops import replay_v173_outside as replay
from standalone.verified_decode import rule_revision, SOURCE


class OutsideReplayTest(unittest.TestCase):
    def setUp(self):
        self.stamp = datetime(2026, 12, 13, 9, 45, 51, 100021)
        self.identity = {str(i): i for i in (3, 4, 5, 6, 7, 11)}
        rule = dict(mode="numeric", signed=False, scale="1")
        self.frame = dict(status="ok", quality="good", ingest_source="rakurs_full_scan",
                          device_id=1, serial_number="fixture", function_code=3,
                          start_address=500, captured_at_utc=self.stamp, poll_id=4,
                          frame_id=17, words=[0, 23])
        self.targets, self.rows = [], []
        for i in (0, 1):
            rev = rule_revision(rule, self.identity, "fixture", 3, 500+i, 1)
            self.targets.append((dict(field_id=i+1, device_id=1, field_key=str(i), rule_json=rule,
                serial_number="fixture", identity_words_json=self.identity, function_code=3,
                mapping_revision=rev, start_address=500+i, word_count=1, field_unit="W",
                signal_key="s"+str(i), signal_id=10+i, signal_unit="kW"), self.stamp))
            v = self.frame["words"][i]
            self.rows.append(dict(field_id=i+1, sample_stamp=self.stamp, sample_quality="good",
                sample_source=SOURCE, sample_decimal=Decimal(v), sample_text=None, sample_words=[v],
                evidence_frame_id=17, evidence_poll_id=4, evidence_revision=rev, evidence_signal_id=10+i,
                signal_stamp=self.stamp, signal_decimal=Decimal(v)/1000,
                signal_quality="good", signal_source=SOURCE))

    def run_slot(self, deadline=float("inf")):
        with patch.object(replay, "load_frame", return_value=(self.frame, self.identity, None, None)) as load, \
             patch.object(replay, "emit") as emit:
            result = replay.replay_slot(Mock(), None, 1, self.targets, deadline)
            self.assertNotIn("fixture", str(emit.call_args_list))
            self.assertLessEqual(load.call_count, 1)
            return dict(result)

    def test_shared_frame_zero_mismatch_and_missing(self):
        with patch.object(replay, "stored_rows", return_value=self.rows):
            self.assertEqual(self.run_slot(), {"PASS": 2})
            self.rows[1]["signal_decimal"] = 0
            self.assertEqual(self.run_slot(), {"PASS": 1, "FAIL": 1})
            self.rows.pop()
            self.assertEqual(self.run_slot(), {"PASS": 1, "PARTIAL": 1})
            self.assertEqual(self.run_slot(0), {"PARTIAL": 2})

    def test_wrong_timestamp_and_timeout(self):
        with patch.object(replay, "stored_rows", side_effect=RuntimeError(3024)):
            self.assertEqual(self.run_slot(), {"PARTIAL": 2})
        self.rows[0]["sample_stamp"] = self.stamp.replace(microsecond=100022)
        with patch.object(replay, "stored_rows", return_value=self.rows):
            with self.assertRaisesRegex(ValueError, "storage key"):
                self.run_slot()

    def test_inventory_from_real_output_and_revision_check(self):
        import io
        from contextlib import redirect_stdout
        from standalone.ops.audit_v173_profile import inventory
        bindings = [dict(self.targets[0][0], device_id=i, start_address=500 if i==1 else 600)
                    for i in (1, 2)]
        m = Mock()
        m.one.return_value = dict(utc=self.stamp)
        m.rows.side_effect = [bindings, []]
        out = io.StringIO()
        with redirect_stdout(out), \
             patch("standalone.ops.audit_v173_profile.field_latest",
                   return_value={1: dict(observed_at_utc=self.stamp)}), \
             patch("standalone.ops.audit_v173_profile.sample_state", return_value="bound_current_evidence"):
            replay.emit("LATEST_ONLY", dict(sha="a"*40, replay=False, scope="enabled_bindings"))
            self.assertTrue(inventory(m, None))
            print("PROFILE_INVENTORY=COMPLETE G7=OPEN")
        lines = out.getvalue().splitlines()
        source, fields = replay.read_inventory(lines)
        self.assertEqual(source, "a"*40)
        self.assertEqual(replay.select_targets(fields, bindings, self.stamp), {1: [(bindings[0], self.stamp)]})
        bindings[0]["mapping_revision"] = "d"*64
        with self.assertRaises(ValueError):
            replay.select_targets(fields, bindings, self.stamp)
        for invalid in (lines[:-1], lines+lines, lines[1:]):
            with self.assertRaises(ValueError):
                replay.read_inventory(invalid)
