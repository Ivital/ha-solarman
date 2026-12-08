"""V132 live publication: exact frame evidence or explicit unavailable state."""
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import paired_snapshot as p

T = datetime(2026, 12, 8, 18, 31, 21, 945462)


def report():
    devices = []
    for i in range(2):
        stamp = T + timedelta(microseconds=i * 1023874)
        fields = {}
        for key, value, unit, signal in (
            ("p3_0220", 0, "W", "pv_power"),
            ("p3_0211", 1125, "W", None),
            ("p3_0184", 0, "W", "grid_power"),
            ("p3_0156", 1174, "W", None),
            ("p3_0155", 73, "%", "battery_soc"),
        ):
            fields[key] = dict(value=Decimal(value), unit=unit, frame_id=10+i,
                               observed_at_utc=stamp, signal_key=signal,
                               mapping_revision="a"*64)
        devices.append(dict(device_id=i+1, fields=fields))
    return dict(state="available", wire_verified=True, capture_layout="wide_v100",
                batch_id="v100p_"+"a"*32, frame_ids=[10, 11, 12, 13],
                device_keys=["deye_inverter_1", "deye_inverter_2"], devices=devices)


class CoherentSnapshotTests(unittest.TestCase):
    def test_exact_core_preserves_zero_units_and_original_times(self):
        core = p.coherent_core(report())
        self.assertEqual(set(core), {"deye_inverter_1", "deye_inverter_2"})
        for key, values in core.items():
            self.assertEqual(set(values), set(p.CORE_KEYS))
            self.assertEqual(len({v["observed_at_utc"] for v in values.values()}), 1)
            self.assertEqual(values["grid_power"]["value_decimal"], 0)
            self.assertEqual(values["pv_power"]["value_decimal"], 0)
            self.assertEqual(values["load_power"]["value_decimal"], Decimal("1.125"))
            self.assertFalse(values["battery_power"]["sign_verified"])
        self.assertNotEqual(core["deye_inverter_1"]["pv_power"]["observed_at_utc"],
                            core["deye_inverter_2"]["pv_power"]["observed_at_utc"])

    def test_missing_or_mismatched_evidence_never_publishes(self):
        r = report()
        del r["devices"][1]["fields"]["p3_0155"]
        self.assertIsNone(p.coherent_core(r))
        r = report()
        r["devices"][1]["fields"]["p3_0155"]["observed_at_utc"] -= timedelta(seconds=12)
        self.assertIsNone(p.coherent_core(r))
        r = report()
        r["devices"][1]["fields"]["p3_0155"]["frame_id"] = 10
        self.assertIsNone(p.coherent_core(r))
        r = report()
        r["devices"][0]["fields"]["p3_0184"]["signal_key"] = None
        self.assertIsNone(p.coherent_core(r))

    def test_capture_and_decode_pending_retry_without_old_values(self):
        pending = report()
        pending["devices"][0]["fields"] = {}
        with patch.object(p, "load_paired_snapshot", side_effect=[
                p.unavailable("incomplete_batch", pending["batch_id"]), pending, report()]) as load:
            pause = Mock()
            result = p.load_live_paired_snapshot(Mock(), [], clock=lambda: T, pause=pause)
        self.assertEqual(result["core_state"], "available")
        self.assertEqual(result["read_attempts"], 3)
        self.assertEqual(load.call_count, 3)
        self.assertEqual(pause.call_count, 2)

    def test_retry_exhaustion_and_physical_failure_fail_closed(self):
        pending = report()
        pending["devices"][0]["fields"] = {}
        with patch.object(p, "load_paired_snapshot", return_value=pending) as load:
            result = p.load_live_paired_snapshot(Mock(), [], clock=lambda: T, pause=Mock(), attempts=2)
        self.assertEqual(result["state"], "awaiting_core_evidence")
        self.assertEqual(result["core_state"], "unavailable")
        self.assertNotIn("core", result)
        self.assertEqual(load.call_count, 2)
        with patch.object(p, "load_paired_snapshot", return_value=p.unavailable("wire_verification_failed")) as load:
            pause = Mock()
            result = p.load_live_paired_snapshot(Mock(), [], clock=lambda: T, pause=pause)
        self.assertEqual(result["state"], "wire_verification_failed")
        load.assert_called_once()
        pause.assert_not_called()

    def test_independent_core_is_separate_and_not_a_fallback(self):
        devices = [{"device_key": "deye_inverter_1", "values": {
            "battery_soc": {"observed_at_utc": T-timedelta(seconds=12)}, "battery_voltage": {"value_decimal": 52}}}]
        p.apply_coherent_core(devices, p.unavailable("incomplete_batch"), Mock(), T)
        self.assertNotIn("battery_soc", devices[0]["values"])
        self.assertIn("battery_soc", devices[0]["independent_core"])
        self.assertIn("battery_voltage", devices[0]["values"])
        core = p.coherent_core(report())
        p.apply_coherent_core(devices, dict(core=core, core_state="available"), Mock(), T)
        self.assertEqual(devices[0]["values"]["battery_soc"]["observed_at_utc"], T)
        self.assertEqual(devices[0]["paired_core_state"], "available")


if __name__ == "__main__":
    unittest.main()
