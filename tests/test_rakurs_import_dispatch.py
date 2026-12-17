"""Fail-closed dispatch authorization and command boundary regressions."""
from datetime import date
import json
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/rakurs"))
from standalone import import_dispatch as d

BATCH, PLAN, TOKEN = ("a"*64, "b"*64, "c"*64)
AUDIT = {"operation":"audit","batch":BATCH,"token":TOKEN}
APPLY = dict(AUDIT,operation="apply",plan=PLAN)
DERIVED = dict(AUDIT,operation="derived",day="2025-01-01",subsystem="mppt")


class DispatchTests(unittest.TestCase):
    def test_diagnostic_does_not_leak_exception_text_or_child_stderr(self):
        err = io.StringIO()
        with patch.object(d.sys, "stderr", err):
            with self.assertRaises(RuntimeError):
                d.checked("authorize", MagicMock(side_effect=RuntimeError("PRIVATE_TOKEN")))
        row = json.loads(err.getvalue().split("=", 1)[1])
        self.assertEqual(row, {"stage":"authorize", "exception":"RuntimeError"})
        self.assertNotIn("PRIVATE_TOKEN", err.getvalue())
        for raw, expected in ((b"password PRIVATE_TOKEN", "UNCLASSIFIED"),
                              (b"MYSQL_ERROR=1045\nPRIVATE_TOKEN", "MYSQL_1045"),
                              (b"setpriv: PRIVATE_TOKEN", "setpriv"),
                              (b"", "EMPTY")):
            self.assertEqual(d.child_error(io.BytesIO(raw)), expected)

    def test_closed_request_schema(self):
        for item in (AUDIT, APPLY, DERIVED, {"operation":"ready"}):
            self.assertEqual(d.request(json.dumps(item).encode()+b"\n"),item)
        for item in (dict(AUDIT,path="/tmp/evil"),dict(APPLY,plan="bad"),
                     dict(AUDIT,token=None),dict(DERIVED,day="2099-01-01"),
                     dict(DERIVED,subsystem="shell"),dict(AUDIT,operation="exec")):
            with self.assertRaises((ValueError,TypeError)):
                d.request(json.dumps(item).encode()+b"\n")
        with self.assertRaises(ValueError):
            d.request(b'{"operation":"ready","operation":"ready"}\n')
        with self.assertRaises(ValueError):
            d.request(b'{"operation":"ready"}')

    def test_exact_lease_and_approval(self):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value=("apply",PLAN)
        d.authorize(db,APPLY)
        self.assertEqual(cur.execute.call_args.args[1],(BATCH,TOKEN))
        with self.assertRaises(PermissionError):
            d.authorize(db,dict(APPLY,plan="d"*64))
        with self.assertRaises(PermissionError):
            d.authorize(db,AUDIT)
        cur.fetchone.return_value=None
        with self.assertRaises(PermissionError):
            d.authorize(db,APPLY)
        cur.fetchone.return_value=("plan_refresh",PLAN)
        d.authorize(db,dict(AUDIT,operation="verify"))

    def test_derived_requires_step_lease(self):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value=(1,)
        d.authorize(db,DERIVED)
        self.assertEqual(cur.execute.call_args.args[1],(BATCH,"2025-01-01","mppt",TOKEN))
        cur.fetchone.return_value=None
        with self.assertRaises(PermissionError):
            d.authorize(db,DERIVED)

    @patch.object(d,"archive")
    @patch.object(d,"connect")
    @patch.object(d,"idle")
    def test_no_exec_when_unapproved(self,idle,connect,archive):
        cur=connect.return_value.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value=None
        with self.assertRaises(PermissionError):
            d.dispatch(APPLY)
        archive.assert_not_called()
        idle.side_effect=RuntimeError("busy")
        with self.assertRaises(RuntimeError):
            d.dispatch({"operation":"ready"})

    @patch.object(d,"idle",return_value="RAKURS_IMPORT_DISPATCH_V1_IDLE")
    @patch.object(d.subprocess,"run")
    def test_fixed_derived_command(self,run,idle):
        run.return_value.stdout=b'[]'
        self.assertEqual(d.derived(DERIVED),"[]")
        args=run.call_args.args[0]
        self.assertEqual(args[0],"/usr/bin/systemd-run")
        self.assertIn("--uid=rakurs-rollup",args)
        self.assertIn("LoadCredential=pv-topology.json:/etc/rakurs/pv-topology.json",args)
        self.assertEqual(args[-4:],["standalone.mppt_rollup","refresh","--date","2025-01-01"])
        self.assertNotIn("shell",run.call_args.kwargs)
        self.assertNotIn(TOKEN,args)
        self.assertNotIn(BATCH,args)

    @patch.object(d.pwd,"getpwnam")
    def test_child_is_never_root(self,pwd):
        pwd.return_value.pw_uid=0
        with self.assertRaises(PermissionError):
            d.as_user("root",{},"/usr/bin/python3",[])
        pwd.return_value.pw_uid=1001
        pwd.return_value.pw_gid=1002
        args=d.as_user("rakurs",{},"/usr/bin/python3",["-V"])
        self.assertEqual(args[:5],["/usr/bin/setpriv","--reuid","1001","--regid","1002"])
        self.assertIn("-i",args)


if __name__=="__main__":
    unittest.main()
