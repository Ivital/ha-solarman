"""Offline SQL reconnect tests; never connect to a real server."""
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import poll_worker as worker
from pymysql import err


class SQLReconnectTests(unittest.TestCase):
    def test_closed_interface_reconnects_once_with_fresh_session(self):
        old = MagicMock(open=False)
        new = MagicMock(open=True)
        capture = object()
        with (
            patch.object(worker, "connect", side_effect=[old, new]) as connect,
            patch.object(worker, "run_connected",
                         side_effect=[err.InterfaceError(0, ""), None]) as run,
            patch.object(worker.time, "sleep") as sleep,
        ):
            worker.run_with_reconnect(capture)
        self.assertEqual(connect.call_count, 2)
        self.assertEqual([c.args for c in run.call_args_list],
                         [(old, capture), (new, capture)])
        sleep.assert_called_once_with(2)
        old.close.assert_called_once()
        new.close.assert_called_once()
        old.ping.assert_not_called()
        old.commit.assert_not_called()

    def test_interface_error_on_open_connection_is_fatal(self):
        self.assert_fatal(err.InterfaceError(0, ""), True)

    def test_other_interface_error_is_fatal(self):
        self.assert_fatal(err.InterfaceError(1, "unexpected"), False)

    def test_auth_tls_and_schema_failures_remain_fatal(self):
        for code in (1045, 2026, 1142, 1146):
            with self.subTest(code=code):
                self.assert_fatal(err.OperationalError(code, "fixture"), False)

    def assert_fatal(self, error, is_open):
        db = MagicMock(open=is_open)
        with (
            patch.object(worker, "connect", return_value=db) as connect,
            patch.object(worker, "run_connected", side_effect=error),
            patch.object(worker.time, "sleep") as sleep,
        ):
            with self.assertRaises(type(error)) as caught:
                worker.run_with_reconnect(None)
        self.assertIs(caught.exception, error)
        connect.assert_called_once()
        sleep.assert_not_called()
        db.close.assert_called_once()

    def test_interface_error_before_connection_is_fatal(self):
        with (
            patch.object(worker, "connect", side_effect=err.InterfaceError(0, "")),
            patch.object(worker, "run_connected") as run,
            patch.object(worker.time, "sleep") as sleep,
        ):
            with self.assertRaises(err.InterfaceError):
                worker.run_with_reconnect(None)
        run.assert_not_called()
        sleep.assert_not_called()

    def test_existing_operational_reconnect_and_backoff_unchanged(self):
        sessions = [MagicMock(open=False), MagicMock(open=False), MagicMock(open=True)]
        with (
            patch.object(worker, "connect", side_effect=sessions),
            patch.object(worker, "run_connected", side_effect=[
                err.OperationalError(2013, "lost"),
                err.InterfaceError(0, ""), None]),
            patch.object(worker.time, "sleep") as sleep,
        ):
            worker.run_with_reconnect(None)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [2, 4])
        for db in sessions:
            db.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
