import errno
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import poll_worker as worker
from standalone.modbus_archive import normalize
from standalone.modbus_wire import crc16


CONFIG = dict(device_key="deye_inverter_1", gateway_ip="192.168.89.104",
              gateway_port=50004, transport="rtu_tcp", slave_id=1,
              function_code=3, register_address=587, register_count=8,
              timeout_ms=1000)


class TransportEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"RAKURS_ALLOWED_GATEWAY_IPS": CONFIG["gateway_ip"]})
        self.env.start()
        self.addCleanup(self.env.stop)

    def check_failure(self, payload, stage, status="error"):
        frame = payload["frames"][0]
        self.assertEqual(payload["quality"], "partial")
        self.assertEqual(frame["status"], status)
        self.assertTrue(frame["error_code"].startswith("TCP_"+stage+"_"))
        self.assertIsNone(frame["response_hex"])
        self.assertEqual(frame["words"], [])
        self.assertEqual(frame["bits"], [])
        self.assertEqual(payload["fields"], [])
        self.assertEqual(payload["signals"], [])
        normalize(payload)

    def test_connect_refusal_archived_once(self):
        with patch.object(worker.socket, "create_connection",
                          side_effect=ConnectionRefusedError(errno.ECONNREFUSED, "fixture")) as connect:
            payload = worker.poll_probe(CONFIG)
        self.check_failure(payload, "CONNECT")
        connect.assert_called_once()

    def test_receive_reset_then_next_scheduled_probe_succeeds(self):
        failed = MagicMock()
        failed.__enter__.return_value = failed
        failed.recv.side_effect = ConnectionResetError(errno.ECONNRESET, "fixture")
        good = MagicMock()
        good.__enter__.return_value = good
        body = bytes([1, 3, 16]) + bytes(16)
        reply = body + crc16(body).to_bytes(2, "little")
        good.recv.side_effect = [reply[:3], reply[3:]]
        with patch.object(worker.socket, "create_connection", side_effect=[failed, good]) as connect:
            first = worker.poll_probe(CONFIG)
            self.check_failure(first, "RECEIVE")
            self.assertEqual(connect.call_count, 1)
            self.assertEqual(first["frames"][0]["error_code"], "TCP_RECEIVE_ECONNRESET")
            failed.__exit__.assert_called_once()
            second = worker.poll_probe(CONFIG)
        self.assertEqual(connect.call_count, 2)
        self.assertEqual(second["quality"], "good")
        self.assertIsNone(second["frames"][0]["error_code"])
        self.assertNotEqual(first["poll_uid"], second["poll_uid"])
        normalize(second)

    def test_send_failure_not_replayed(self):
        sock = MagicMock()
        sock.__enter__.return_value = sock
        sock.sendall.side_effect = BrokenPipeError(errno.EPIPE, "fixture")
        with patch.object(worker.socket, "create_connection", return_value=sock) as connect:
            self.check_failure(worker.poll_probe(CONFIG), "SEND")
        connect.assert_called_once()
        sock.sendall.assert_called_once()
        sock.recv.assert_not_called()

    def test_timeout_has_stage(self):
        with patch.object(worker.socket, "create_connection",
                          side_effect=worker.socket.timeout("fixture")):
            self.check_failure(worker.poll_probe(CONFIG), "CONNECT", "timeout")

    def test_unknown_os_error_and_allowlist_fail_closed(self):
        with patch.object(worker.socket, "create_connection",
                          side_effect=OSError(errno.EACCES, "fixture")):
            with self.assertRaises(OSError):
                worker.poll_probe(CONFIG)
        with patch.dict(os.environ, {"RAKURS_ALLOWED_GATEWAY_IPS": "192.168.89.105"}):
            with patch.object(worker.socket, "create_connection") as connect:
                with self.assertRaises(PermissionError):
                    worker.poll_probe(CONFIG)
                connect.assert_not_called()

    def test_invalid_wire_reply_remains_rejected(self):
        sock = MagicMock()
        sock.__enter__.return_value = sock
        sock.recv.side_effect = [bytes([1, 3, 2])]
        with patch.object(worker.socket, "create_connection", return_value=sock):
            with self.assertRaises(ValueError):
                worker.poll_probe(CONFIG)


if __name__ == "__main__":
    unittest.main()
