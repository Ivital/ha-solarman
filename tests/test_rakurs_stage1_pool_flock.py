"""Tests for per-thread MySQL connection reuse and cross-worker export flock."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import app as a


def _fake_db():
    db = MagicMock()
    db.open = True
    db.close.side_effect = lambda: setattr(db, "open", False)
    return db


class ThreadLocalPoolTests(unittest.TestCase):
    def setUp(self):
        a._DB_LOCAL.conn = None
        a._DB_LOCAL.last_used = 0.0

    def tearDown(self):
        a._DB_LOCAL.conn = None
        a._DB_LOCAL.last_used = 0.0

    def test_reuses_healthy_connection_and_resets_transaction_on_teardown(self):
        db1 = _fake_db()
        with patch.dict(a.app.config, {"TESTING": False}), patch.object(a, "open_db", return_value=db1) as opener:
            with a.app.app_context():
                self.assertIs(a.conn(), db1)
            db1.rollback.assert_called_once()
            db1.autocommit.assert_called_once_with(True)
            db1.close.assert_not_called()
            with a.app.app_context():
                self.assertIs(a.conn(), db1)
                self.assertEqual(a.g.db_connect_ms, 0.0)
            db1.ping.assert_called_once_with(reconnect=False)
            opener.assert_called_once()

    def test_replaces_stale_or_failed_connection(self):
        db1, db2 = _fake_db(), _fake_db()
        db1.ping.side_effect = a.pymysql.err.OperationalError(2006, "gone away")
        with patch.dict(a.app.config, {"TESTING": False}), patch.object(a, "open_db", side_effect=[db1, db2]) as opener:
            with a.app.app_context():
                self.assertIs(a.conn(), db1)
            with a.app.app_context():
                self.assertIs(a.conn(), db2)
            db1.close.assert_called_once()
            self.assertEqual(opener.call_count, 2)

    def test_closes_connection_when_request_raises(self):
        db1 = _fake_db()
        with patch.dict(a.app.config, {"TESTING": False}), patch.object(a, "open_db", return_value=db1):
            with self.assertRaises(RuntimeError):
                with a.app.app_context():
                    self.assertIs(a.conn(), db1)
                    raise RuntimeError("boom")
            db1.close.assert_called_once()
            self.assertIsNone(a._DB_LOCAL.conn)


class CrossProcessExportLockTests(unittest.TestCase):
    def test_flock_blocks_second_process_and_releases_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"RUNTIME_DIRECTORY": td}):
                fd = a._acquire_engineering_export_lock()
                self.assertIsNotNone(fd)
                self.assertTrue(a._ENGINEERING_EXPORT_LOCK.locked())
                lock_file = str(Path(td) / "rakurs-engineering-export.lock")
                try:
                    self.assertIsNone(a._acquire_engineering_export_lock())
                    probe = subprocess.run(
                        [sys.executable, "-c",
                         "import fcntl,os,sys; fd=os.open(sys.argv[1],os.O_CREAT|os.O_RDWR,0o600); "
                         "fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)",
                         lock_file],
                        capture_output=True,
                    )
                    self.assertNotEqual(probe.returncode, 0)
                finally:
                    a._release_engineering_export_lock(fd)
                self.assertFalse(a._ENGINEERING_EXPORT_LOCK.locked())
                probe2 = subprocess.run(
                    [sys.executable, "-c",
                     "import fcntl,os,sys; fd=os.open(sys.argv[1],os.O_CREAT|os.O_RDWR,0o600); "
                     "fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB); fcntl.flock(fd,fcntl.LOCK_UN); os.close(fd)",
                     lock_file],
                    capture_output=True,
                )
                self.assertEqual(probe2.returncode, 0)


if __name__ == "__main__":
    unittest.main()
