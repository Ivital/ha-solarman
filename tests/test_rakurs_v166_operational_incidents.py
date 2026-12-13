"""Local operational incident durability; no MySQL or Modbus access."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sys
import unittest
import sqlite3

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import alert_monitor as monitor


class IncidentStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"state.json"
        self.start=datetime(2026,12,1,tzinfo=timezone.utc)

    def event(self,i,kind="active"):
        return dict(key="signal_example",label="Перевірка АКБ",kind=kind,
                    at=monitor.iso(self.start+timedelta(seconds=i)),start=None,reason=None)

    def test_migrate_keep_more_than_200_and_stable_paging(self):
        seed=monitor.empty_state()
        seed["events"]=[self.event(i) for i in range(200)]
        monitor.write_legacy_state(seed,self.path)
        state=monitor.empty_state()
        state["events"]=[self.event(i) for i in range(100,300)]
        monitor.write_state(state,self.path)
        monitor.write_state(state,self.path)
        self.assertEqual(monitor.read_state(self.path),state)
        self.assertEqual(monitor.incident_path(self.path).stat().st_mode&0o777,0o600)
        first=monitor.incident_history(path=self.path,limit=100,search="перевірка")
        self.assertEqual(len(first["events"]),100)
        self.assertEqual(first["snapshot"],"300")
        state["events"]=[self.event(i) for i in range(101,301)]
        monitor.write_state(state,self.path)
        ids=[e["id"] for e in first["events"]]
        page=first
        while page["has_more"]:
            page=monitor.incident_history(path=self.path,limit=100,search="перевірка",
                 snapshot=int(first["snapshot"]),before=int(page["next_before"]))
            ids.extend(e["id"] for e in page["events"])
        self.assertEqual([int(i) for i in ids],list(range(300,0,-1)))
        self.assertEqual(monitor.incident_history(path=self.path)["snapshot"],"301")

    def test_transaction_and_projection_failure(self):
        state=monitor.empty_state()
        state["events"]=[self.event(1)]
        monitor.write_state(state,self.path)
        bad={**state,"events":[self.event(1),self.event(2),self.event(3,"invalid")]}
        with self.assertRaises(ValueError):
            monitor.write_state(bad,self.path)
        self.assertEqual(monitor.read_state(self.path),state)
        self.assertEqual(monitor.incident_history(path=self.path)["snapshot"],"1")
        new={**state,"events":[self.event(1),self.event(2,"recovered")]}
        with patch.object(monitor,"write_legacy_state",side_effect=OSError("projection failed")):
            with self.assertRaises(OSError):
                monitor.write_state(new,self.path)
        self.assertEqual(monitor.read_state(self.path),new)
        self.assertEqual(monitor.read_legacy_state(self.path),state)
        self.assertEqual(len(monitor.incident_history(path=self.path,kind="recovered")["events"]),1)
        monitor.write_state(new,self.path)
        self.assertEqual(monitor.read_legacy_state(self.path),new)
        self.assertEqual(monitor.incident_history(path=self.path)["snapshot"],"2")

    def test_uninstalled_and_invalid_filters(self):
        self.assertEqual(monitor.incident_history(path=self.path)["state"],"not_installed")
        for args in ({"before":1},{"limit":101},{"kind":"alarm"},{"search":"a"*121},{"snapshot":-1}):
            with self.assertRaises(ValueError):
                monitor.incident_history(path=self.path,**args)
        self.assertFalse(monitor.incident_path(self.path).exists())
        state=monitor.empty_state()
        state["events"]=[self.event(1,"invalid")]
        with self.assertRaises(ValueError):
            monitor.write_state(state,self.path)
        self.assertFalse(monitor.incident_path(self.path).exists())
        self.assertFalse(self.path.exists())


if __name__=="__main__":
    unittest.main()
