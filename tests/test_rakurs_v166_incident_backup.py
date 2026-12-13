"""Backup and isolated restore of the operational incident store."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]/"deploy/rakurs"
sys.path.insert(0,str(ROOT))
from standalone import alert_monitor as monitor
spec=importlib.util.spec_from_file_location("incident_backup",ROOT/"standalone/ops/backup_operational_incidents.py")
backup=importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


class IncidentBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.active=self.root/"active"
        self.active.mkdir(mode=0o700)
        self.dest=self.root/"backups"
        self.dest.mkdir(mode=0o700)
        self.path=self.active/"state.json"
        self.source=monitor.incident_path(self.path)
        self.state=monitor.empty_state()
        now=datetime(2026,12,13,tzinfo=timezone.utc)
        self.state["checked_at_utc"]=monitor.iso(now)
        self.state["events"]=[dict(key="slot_1",label="Діагностика",kind="active",
                                  at=monitor.iso(now+timedelta(seconds=i)),start=None,reason=None)
                              for i in range(300)]
        monitor.write_state(self.state,self.path)

    def test_online_backup_and_restore(self):
        first=backup.backup(self.source,self.dest)
        path=Path(first["backup"])
        self.assertEqual(first["events"],300)
        self.assertEqual(first["max_id"],300)
        self.assertEqual(first["isolated_restore"],"PASS")
        self.assertFalse(first["active_restore"])
        self.assertEqual(path.stat().st_mode&0o777,0o600)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),first["sha256"])
        with closing(backup.connect_read(path)) as copy, closing(backup.connect_read(self.source)) as source:
            self.assertEqual(copy.execute("SELECT * FROM incidents ORDER BY id").fetchall(),
                             source.execute("SELECT * FROM incidents ORDER BY id").fetchall())
            self.assertEqual(copy.execute("SELECT * FROM monitor_state").fetchall(),
                             source.execute("SELECT * FROM monitor_state").fetchall())
        second=backup.backup(self.source,self.dest)
        self.assertNotEqual(first["backup"],second["backup"])
        self.assertEqual(len(list(self.dest.glob("incidents-*.sqlite3"))),2)
        self.assertEqual(monitor.read_state(self.path),self.state)

    def test_missing_checkpoint_event_fails_without_publication(self):
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("DELETE FROM incidents WHERE id=1")
            db.commit()
        with self.assertRaises(ValueError):
            backup.backup(self.source,self.dest)
        self.assertEqual(list(self.dest.iterdir()),[])

    def test_reject_unsafe_or_failed_backup(self):
        with self.assertRaises(ValueError):
            backup.backup(self.source,self.active)
        self.dest.chmod(0o755)
        with self.assertRaises(ValueError):
            backup.backup(self.source,self.dest)
        self.dest.chmod(0o700)
        with patch.object(backup,"inspect",side_effect=ValueError("bad restore")):
            with self.assertRaises(ValueError):
                backup.backup(self.source,self.dest)
        self.assertEqual(list(self.dest.iterdir()),[])


if __name__=="__main__":
    unittest.main()
