"""Per-worker MySQL reuse and cross-worker export coordination."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/rakurs"))
from standalone import app as a


class ThreadLocalConnectionReuseTests(unittest.TestCase):
    def setUp(self):
        self.old_testing = a.app.testing
        self.old_conn = getattr(a._DB_LOCAL, "conn", None)
        self.old_last_used = getattr(a._DB_LOCAL, "last_used", None)
        a.app.testing = False
        a._DB_LOCAL.conn = None
        a._DB_LOCAL.last_used = 0.0

    def tearDown(self):
        current = getattr(a._DB_LOCAL, "conn", None)
        if current is not None and current is not self.old_conn:
            try:
                current.close()
            except Exception:
                pass
        a._DB_LOCAL.conn = self.old_conn
        if self.old_last_used is None:
            try:
                del a._DB_LOCAL.last_used
            except AttributeError:
                pass
        else:
            a._DB_LOCAL.last_used = self.old_last_used
        a.app.testing = self.old_testing

    def test_connection_is_reused_per_thread_and_sanitized_at_request_end(self):
        db = MagicMock()
        db.open = True
        with patch.object(a, "_DB_POOL_ENABLED", True), patch.object(
            a, "open_db", return_value=db
        ) as connect:
            with a.app.app_context():
                self.assertIs(a.conn(), db)
            with a.app.app_context():
                self.assertIs(a.conn(), db)

        connect.assert_called_once_with()
        db.ping.assert_called_once_with(reconnect=False)
        self.assertEqual(db.rollback.call_count, 2)
        db.autocommit.assert_called_with(True)
        db.close.assert_not_called()

    def test_stale_socket_is_closed_and_replaced_after_ping_failure(self):
        stale, fresh = MagicMock(), MagicMock()
        stale.open = fresh.open = True
        stale.ping.side_effect = a.pymysql.err.OperationalError(2006, "server gone")
        with patch.object(a, "_DB_POOL_ENABLED", True), patch.object(
            a, "open_db", return_value=fresh
        ) as connect:
            a._DB_LOCAL.conn = stale
            a._DB_LOCAL.last_used = a.monotonic()
            with a.app.app_context():
                self.assertIs(a.conn(), fresh)

        connect.assert_called_once_with()
        stale.close.assert_called_once_with()
        fresh.ping.assert_not_called()
        fresh.close.assert_not_called()

    def test_testing_mode_bypasses_reuse_and_closes_each_connection(self):
        first, second = MagicMock(), MagicMock()
        first.open = second.open = True
        a.app.testing = True
        with patch.object(a, "_DB_POOL_ENABLED", True), patch.object(
            a, "open_db", side_effect=[first, second]
        ) as connect:
            with a.app.app_context():
                self.assertIs(a.conn(), first)
            with a.app.app_context():
                self.assertIs(a.conn(), second)

        self.assertEqual(connect.call_count, 2)
        first.close.assert_called_once_with()
        second.close.assert_called_once_with()
        first.ping.assert_not_called()


class CrossWorkerExportLockTests(unittest.TestCase):
    def _child_attempt(self, path):
        code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from standalone import app as runtime
runtime._export_lock_path = lambda: Path(sys.argv[1])
fd = runtime._acquire_engineering_export_lock()
print("busy" if fd is None else "acquired", flush=True)
if fd is not None:
    runtime._release_engineering_export_lock(fd)
"""
        root = str(Path(__file__).resolve().parents[1] / "deploy/rakurs")
        result = subprocess.run(
            [sys.executable, "-c", code, str(path), root],
            capture_output=True, text=True, timeout=15, check=True,
        )
        return result.stdout.strip()

    def test_file_lock_excludes_a_separate_worker_process_and_releases(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = Path(directory) / "engineering.lock"
            with patch.object(a, "_export_lock_path", return_value=lock_path):
                fd = a._acquire_engineering_export_lock()
                self.assertIsNotNone(fd)
                try:
                    self.assertEqual(self._child_attempt(lock_path), "busy")
                finally:
                    a._release_engineering_export_lock(fd)
                self.assertEqual(self._child_attempt(lock_path), "acquired")

    def test_lock_path_uses_systemd_runtime_directory(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"RUNTIME_DIRECTORY": directory}
        ):
            self.assertEqual(
                a._export_lock_path(),
                Path(directory) / "rakurs-engineering-export.lock",
            )

    @unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "requires Linux no-follow open")
    def test_symlink_lock_path_fails_closed_and_releases_local_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "target"
            target.write_text("untouched")
            link = root / "engineering.lock"
            link.symlink_to(target)
            with patch.object(a, "_export_lock_path", return_value=link):
                self.assertIsNone(a._acquire_engineering_export_lock())
                self.assertFalse(a._ENGINEERING_EXPORT_LOCK.locked())
                link.unlink()
                fd = a._acquire_engineering_export_lock()
                self.assertIsNotNone(fd)
                a._release_engineering_export_lock(fd)
            self.assertEqual(target.read_text(), "untouched")

    def test_release_helper_pins_and_installs_the_runtime_unit_transactionally(self):
        root = Path(__file__).resolve().parents[1]
        helper = (root / "deploy/rakurs/standalone/ops/deploy_v166_web_main.sh").read_text()
        manifest = (root / "deploy/rakurs/standalone/ops/web-release.txt").read_text()
        # Only the historical runtime-directory transition installs the unit.
        # Later web-only releases must not reinstall that already deployed unit.
        lines = manifest.splitlines()
        pinned_base = "base=92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e"
        self.assertEqual("rakurs-standalone.service" in lines[1:], lines[0] == pinned_base)
        self.assertIn("f2a924654fc0e3027d3af8610536b165066b10d5", helper)
        self.assertIn("217a6e95113845df71514b7f743d712c06926f54", helper)
        self.assertIn("8fb6d951704be58f83904de8b2221003e447cd97", helper)
        self.assertIn("systemd-analyze verify", helper)
        self.assertIn('SYSTEMD_UNIT=/etc/systemd/system/rakurs-standalone.service', helper)
        self.assertIn("systemctl daemon-reload", helper)
        self.assertIn("RUNTIME_DIRECTORY=PASS", helper)

    def test_systemd_unit_provides_dedicated_runtime_directory(self):
        service = (
            Path(__file__).resolve().parents[1]
            / "deploy/rakurs/standalone/rakurs-standalone.service"
        ).read_text(encoding="utf-8")
        self.assertIn("RuntimeDirectory=rakurs-standalone", service)
        self.assertIn("RuntimeDirectoryMode=0750", service)


if __name__ == "__main__":
    unittest.main()
