"""Offline command queue contract; no external MySQL or hardware."""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from flask import Flask,g
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy"/"rakurs"))
from standalone.config_api import register
from standalone.poll_worker import manual_tick

def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)

class DB:
    def __init__(self,state="idle",target=None):
        self.job=dict(id=1,request_id="a"*32,device_id=target,state=state,
            requested_at_utc=now(),started_at_utc=None,finished_at_utc=None,
            last_error=None,worker_seen_utc=now())
        self.calls=[];self.rowcount=1;self.enabled=0;self.committed=False
    def cursor(self):return self
    def __enter__(self):return self
    def __exit__(self,*a):pass
    def begin(self):pass
    def commit(self):self.committed=True
    def rollback(self):pass
    def execute(self,sql,args=()):
        self.calls.append((sql,args));self.sql=sql;self.rowcount=1
        if "SET request_id=" in sql:
            self.job.update(request_id=args[0],device_id=args[1],state="queued")
        elif "SET state='cancelled'" in sql:self.job["state"]="cancelled"
        elif "SET state='running'" in sql:self.job["state"]="running"
        elif "SET state=%s,last_error=" in sql:
            if self.job["state"] in ("queued","running"):
                self.job.update(state=args[0],last_error=args[1])
        elif "UPDATE rakurs_poll_settings" in sql:self.enabled=args[0]
    def fetchone(self):
        if "FROM rakurs_poll_manual" in self.sql:return dict(self.job)
        if "FROM rakurs_poll_settings" in self.sql:return {"enabled":self.enabled}
        return None
    def fetchall(self):return [{"id":1},{"id":2}]

class ManualPollTests(unittest.TestCase):
    def setUp(self):
        self.db=DB();self.role="admin"
        app=Flask("manual-poll");app.config.update(TESTING=True,SECRET_KEY="offline")
        @app.before_request
        def user():g.rakurs_user={"id":1,"role":self.role}
        register(app,rows=lambda *a:[],one=lambda *a:None,conn=lambda:self.db)
        self.client=app.test_client()
        with self.client.session_transaction() as session:session["csrf"]="token"
    def post(self,path,data,token="token"):
        return self.client.post("/api/v1/config/"+path,json=data,headers={"X-CSRF-Token":token})
    def test_manual_while_auto_disabled_and_duplicate_rejected(self):
        self.assertEqual(self.post("manual-poll",{"device_id":None}).status_code,202)
        self.assertEqual(self.db.enabled,0)
        self.assertEqual(self.db.job["state"],"queued")
        self.assertEqual(self.post("manual-poll",{"device_id":1}).status_code,409)
        self.assertEqual(self.client.get("/api/v1/config/manual-poll").get_json()["job"]["state"],"queued")
    def test_admin_csrf_and_target(self):
        self.role="viewer";self.assertEqual(self.post("manual-poll",{"device_id":1}).status_code,403)
        self.role="admin";self.assertEqual(self.post("manual-poll",{"device_id":1},"bad").status_code,403)
        self.assertEqual(self.post("manual-poll",{"device_id":False}).status_code,400)
        self.assertEqual(self.post("manual-poll",{"device_id":3}).status_code,409)
    def test_stop_cancels_manual(self):
        self.db.job["state"]="running"
        self.assertEqual(self.post("polling",{"enabled":False,"interval_seconds":60}).status_code,200)
        self.assertEqual(self.db.job["state"],"cancelled")
    def test_worker_serializes_both_and_preserves_auto_switch(self):
        self.db.job["state"]="queued";calls=[]
        def capture(db,device,permit,heartbeat):
            self.assertTrue(permit());calls.append(device["id"])
            return {"state":"complete"}
        with patch("standalone.poll_worker.ready_devices",return_value=[{"id":1},{"id":2}]),patch("standalone.poll_worker.runtime"):
            self.assertTrue(manual_tick(self.db,capture))
        self.assertEqual(calls,[1,2]);self.assertEqual(self.db.job["state"],"complete")
        self.assertEqual(self.db.enabled,0)
    def test_interrupted_command_is_not_replayed(self):
        self.db.job["state"]="running"
        with patch("standalone.poll_worker.ready_devices") as ready:
            self.assertTrue(manual_tick(self.db,lambda *a,**k:None));ready.assert_not_called()
        self.assertEqual(self.db.job["state"],"failed")
        self.assertEqual(self.db.job["last_error"],"WORKER_RESTARTED")
    def test_cancel_between_devices(self):
        self.db.job["state"]="queued";calls=[]
        def capture(db,device,permit,heartbeat):
            calls.append(device["id"]);self.db.job["state"]="cancelled"
            return {"state":"disabled"}
        with patch("standalone.poll_worker.ready_devices",return_value=[{"id":1},{"id":2}]),patch("standalone.poll_worker.runtime"):
            manual_tick(self.db,capture)
        self.assertEqual(calls,[1]);self.assertEqual(self.db.job["state"],"cancelled")

if __name__=="__main__":unittest.main()
