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
