"""Paired capture is sequential, bounded and never writes hardware."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy" / "rakurs"))
from standalone import paired_capture as paired
from standalone.modbus_wire import crc16


def device(did):
    return dict(id=did, device_key=f"deye_inverter_{did}",
                gateway_ip="192.168.89.104", gateway_port=50004,
                transport="rtu_tcp", slave_id=did, timeout_ms=1000)


def rtu(body):
    return (body + crc16(body).to_bytes(2, "little")).hex()


def reply(config, *, timeout=False):
    slave = config["slave_id"]
    address = config["register_address"]
    count = config["register_count"]
    words = [0] * count
    stamp = "2026-12-05T12:00:00Z"
    return dict(device_key=config["device_key"], poll_uid="fixture_test",
                quality="partial" if timeout else "good",
                transport="gateway", wire_format="rtu", slave_id=slave,
                observed_at_utc=stamp, ingest_source="rakurs_poll_worker",
                fields=[], signals=[], frames=[dict(
                    function_code=3, start_address=address,
                    requested_count=count, captured_at_utc=stamp,
                    status="timeout" if timeout else "ok",
                    words=[] if timeout else words, bits=[],
                    request_hex=rtu(bytes([slave, 3]) + address.to_bytes(2, "big") + count.to_bytes(2, "big")),
                    response_hex=None if timeout else rtu(bytes([slave, 3, count * 2]) + bytes(count * 2)))])


class PairedCaptureTests(unittest.TestCase):
    def setUp(self):
        self.devices = [device(1), device(2)]
        self.db = MagicMock()
        self.cur = self.db.cursor.return_value.__enter__.return_value
        self.cur.fetchone.return_value = {"enabled": 1}
        self.env = patch.dict(os.environ, {k: "YES" for k in paired.APPROVALS} |
                              {"RAKURS_RAW_REGISTER_EVENTS_APPROVED": "NO"}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.ready = patch.object(paired, "ready_devices", return_value=self.devices).start()
        self.addCleanup(patch.stopall)
        self.probe = patch.object(paired, "poll_probe", side_effect=reply).start()
        self.persist = patch.object(paired, "persist", return_value={"status":"saved", "poll_id":1}).start()
        self.clock = patch.object(paired, "monotonic", return_value=100.0).start()

    def test_sequence_and_batch_identity(self):
        report = paired.capture_paired_snapshot(self.db, list(reversed(self.devices)))
        self.assertEqual((report["state"], report["attempted"], report["saved"], report["good"]),
                         ("complete", 8, 8, 8))
        configs = [call.args[0] for call in self.probe.call_args_list]
        self.assertEqual([(d["id"], d["register_address"], d["register_count"])
                          for d in configs], [(did, a, n) for a, n in paired.SPANS for did in (1, 2)])
        self.assertTrue(all(c["function_code"] == 3 for c in configs))
        self.assertEqual([c["power_snapshot"] for c in configs],
                         [False, False, False, False, True, True, True, True])
        payloads = [call.args[1] for call in self.persist.call_args_list]
        self.assertEqual([p["poll_uid"] for p in payloads],
                         [f'{report["batch"]}_{n:02d}' for n in range(1, 9)])
        self.assertTrue(all(p["ingest_source"] == "rakurs_full_scan" and not p["fields"]
                            and not p["signals"] for p in payloads))

    def test_opt_in_and_physical_pair(self):
        with patch.dict(os.environ, {"RAKURS_PAIRED_SNAPSHOT_APPROVED":"NO"}):
            self.assertEqual(paired.capture_paired_snapshot(self.db, self.devices)["state"], "not_approved")
        self.assertEqual(paired.capture_paired_snapshot(self.db, self.devices[:1])["state"], "not_a_pair")
        self.assertEqual(paired.capture_paired_snapshot(self.db,
                         [device(1), dict(device(2), slave_id=1)])["state"], "not_a_pair")
        self.probe.assert_not_called()
        self.persist.assert_not_called()

    def test_disable_after_heartbeat(self):
        self.cur.fetchone.side_effect = [{"enabled":1}, {"enabled":0}]
        report = paired.capture_paired_snapshot(self.db, self.devices, heartbeat=MagicMock())
        self.assertEqual(report["state"], "disabled")
        self.probe.assert_not_called()

    def test_changed_configuration(self):
        self.ready.return_value = [device(1), dict(device(2), gateway_port=50005)]
        self.assertEqual(paired.capture_paired_snapshot(self.db, self.devices)["state"],
                         "configuration_changed")
        self.probe.assert_not_called()

    def test_budget(self):
        self.clock.side_effect = [100.0, 111.5]
        self.assertEqual(paired.capture_paired_snapshot(self.db, self.devices)["state"], "deadline")
        self.probe.assert_not_called()

    def test_archive_real_timeout_then_stop(self):
        self.probe.side_effect = lambda config: reply(config, timeout=True)
        report = paired.capture_paired_snapshot(self.db, self.devices)
        self.assertEqual((report["state"], report["attempted"], report["saved"], report["good"]),
                         ("partial", 1, 1, 0))
        self.assertEqual(self.persist.call_args.args[1]["frames"][0]["status"], "timeout")

    def test_invalid_reply_not_archived(self):
        def wrong(config):
            data = reply(config)
            data["frames"][0]["response_hex"] = "01030200000000"
            return data
        self.probe.side_effect = wrong
        self.assertEqual(paired.capture_paired_snapshot(self.db, self.devices)["state"], "read_rejected")
        self.persist.assert_not_called()

    def test_sql_failure_propagates_no_retry(self):
        self.persist.side_effect = RuntimeError("database failure")
        with self.assertRaises(RuntimeError):
            paired.capture_paired_snapshot(self.db, self.devices)
        self.probe.assert_called_once()


if __name__ == "__main__":
    unittest.main()
