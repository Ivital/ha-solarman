"""Offline V100 transport regression: no gateway or database connection."""
import importlib.util
from pathlib import Path
import socket
import unittest
from unittest.mock import Mock

path = Path(__file__).resolve().parents[1] / "deploy/rakurs/standalone/persistent_rtu.py"
spec = importlib.util.spec_from_file_location("v100_persistent_rtu", path)
rtu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rtu)


class PersistentTransportTest(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.idle = False
        self.session = rtu.PersistentRTU(clock=lambda: self.now, readable=lambda _: self.idle)
        self.factory = Mock(side_effect=lambda *a, **kw: Mock())
        self.endpoint = ("127.0.0.1", 50006)

    def tearDown(self):
        self.session.close()

    def run_one(self, endpoint=None):
        with self.session.session(endpoint or self.endpoint, self.now + 2.5, self.factory) as sock:
            return sock

    def test_reuses_one_socket_for_sequential_transactions(self):
        first = self.run_one()
        self.now += 15
        second = self.run_one()
        self.assertIs(first, second)
        self.factory.assert_called_once()
        first.close.assert_not_called()
        first.setsockopt.assert_any_call(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        first.setsockopt.assert_any_call(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def test_timeout_closes_and_never_replays(self):
        first = self.run_one()
        with self.assertRaises(socket.timeout):
            with self.session.session(self.endpoint, self.now+2.5, self.factory):
                raise socket.timeout("fixture")
        first.close.assert_called_once()
        with self.assertRaises(rtu.ProbeDeferred):
            self.run_one()
        self.factory.assert_called_once()
        self.now += rtu.QUIET_SECONDS
        self.assertIsNot(self.run_one(), first)
        self.assertEqual(self.factory.call_count, 2)

    def test_bad_crc_or_length_closes_socket(self):
        first = self.run_one()
        with self.assertRaises(ValueError):
            with self.session.session(self.endpoint, self.now+2.5, self.factory):
                raise ValueError("invalid frame fixture")
        first.close.assert_called_once()
        self.assertIsNone(self.session.sock)

    def test_unsolicited_idle_data_is_never_used(self):
        first = self.run_one()
        self.idle = True
        with self.assertRaises(ConnectionError):
            self.run_one()
        first.close.assert_called_once()
        self.factory.assert_called_once()

    def test_endpoint_change_closes_old_connection(self):
        first = self.run_one()
        second = self.run_one(("127.0.0.1", 50007))
        first.close.assert_called_once()
        self.assertIsNot(first, second)

    def test_idle_expiry(self):
        first = self.run_one()
        self.now += rtu.MAX_IDLE_SECONDS
        self.assertIsNot(first, self.run_one())
        first.close.assert_called_once()

    def test_concurrent_transaction_is_rejected(self):
        with self.session.session(self.endpoint, self.now+2.5, self.factory) as first:
            with self.assertRaises(RuntimeError):
                self.run_one()
            first.close.assert_not_called()
        self.assertIs(first, self.run_one())

    def test_connect_error_does_not_replay(self):
        self.factory.side_effect = ConnectionResetError("fixture")
        with self.assertRaises(ConnectionResetError):
            self.run_one()
        self.factory.assert_called_once()
        self.assertIsNone(self.session.sock)
        with self.assertRaises(rtu.ProbeDeferred):
            self.run_one()
        self.factory.assert_called_once()

    def test_admission_is_opt_in_and_defers_extended_without_wire_io(self):
        old_enabled, old_session = rtu.enabled, rtu.collector_session
        try:
            rtu.enabled = False
            rtu.collector_session = self.session
            rtu.admit("rtu_tcp", 10358, 8)
            rtu.activate()
            rtu.admit("rtu_tcp", 604, 105)
            with self.assertRaises(rtu.ProbeDeferred):
                rtu.admit("rtu_tcp", 10358, 8)
            with self.assertRaises(rtu.ProbeDeferred):
                rtu.admit("rtu_tcp", 9999, 2)
            rtu.admit("modbus_tcp", 10358, 8)
            self.session.quiet_until = self.now + 5
            self.assertTrue(rtu.quarantined())
            with self.assertRaises(rtu.ProbeDeferred):
                rtu.admit("rtu_tcp", 587, 8)
            self.factory.assert_not_called()
            self.now += 5
            self.assertFalse(rtu.quarantined())
            rtu.admit("rtu_tcp", 587, 8)
        finally:
            rtu.enabled, rtu.collector_session = old_enabled, old_session

    def test_explicit_close(self):
        first = self.run_one()
        self.session.close()
        self.session.close()
        first.close.assert_called_once()
        self.assertIsNone(self.session.sock)


if __name__ == "__main__":
    unittest.main(verbosity=2)
