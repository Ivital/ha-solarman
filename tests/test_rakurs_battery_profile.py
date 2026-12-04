"""Passport inventory must never become live capacity, BMS mapping or limits."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy/rakurs"))
from standalone import battery_profile as m

PROFILE = {"version": 1, "model": "SE-G5.1 Pro-B", "module_count": 6, "observed_on": "2026-12-04"}

class BatteryProfileTests(unittest.TestCase):
    def test_site_example_and_arithmetic(self):
        example = ROOT / "deploy/rakurs/standalone/battery-profile.site-example.json"
        self.assertEqual(m.validate(json.loads(example.read_text())), PROFILE)
        result = m.describe(PROFILE)
        self.assertEqual(result["nominal_kwh"], 30.72)
        self.assertEqual(result["nominal_ah_if_parallel"], 600)
        self.assertEqual(result["nominal_voltage_v"], 51.2)
        self.assertEqual(result["nominal_window_kwh_at_recommended_dod"], 27.648)
        for key in ("physical_topology_verified", "actual_capacity_verified", "bms_mapping_verified", "operating_current_limits_verified"):
            self.assertIs(result[key], False)
        self.assertNotIn("actual_capacity_kwh", result)
        self.assertNotIn("max_charge_current", result)

    def test_strict_validation(self):
        for key, values in {"version": [True, 1.0, 2], "model": ["other", None], "module_count": [True, "6", 6.0, 0, -1, 65], "observed_on": ["20261204", "2026-02-30", None]}.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    m.validate({**PROFILE, key: value})
        with self.assertRaises(ValueError):
            m.validate({**PROFILE, "actual_capacity_verified": True})

    def test_missing_invalid_and_configured(self):
        with patch.object(m, "load", return_value=None):
            self.assertEqual(m.public_profile(), {"state": "not_configured"})
        with patch.object(m, "load", side_effect=ValueError("private path")):
            self.assertEqual(m.public_profile(), {"state": "configuration_error"})
        with patch.object(m, "load", return_value=PROFILE):
            self.assertEqual(m.public_profile()["profile"]["nominal_kwh"], 30.72)

    def test_unsafe_files(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "profile.json"
            self.assertIsNone(m.load(file))
            file.write_text(json.dumps(PROFILE))
            file.chmod(0o666)
            with self.assertRaises(ValueError):
                m.load(file)
            link = Path(d) / "link"
            link.symlink_to(file)
            with self.assertRaises(OSError):
                m.load(link)

if __name__ == "__main__":
    unittest.main()
