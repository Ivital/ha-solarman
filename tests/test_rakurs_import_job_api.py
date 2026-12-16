"""HTTP boundary regressions: real auth integration is a separate acceptance gate."""
from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock,patch

from flask import Flask,g
import pymysql

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import import_job_api as api

BATCH="a"*64
PLAN="b"*64


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.app=Flask(__name__)
        self.app.secret_key="fixture-only"
        self.app.testing=True
        self.user={"id":7,"role":"admin"}
        @self.app.before_request
        def auth():
            g.rakurs_user=self.user
        self.connect=MagicMock()
        with patch("standalone.auth.audit_event"):
            api.register(self.app,connect_fn=self.connect)
        self.client=self.app.test_client()
        with self.client.session_transaction() as session:
            session["csrf"]="fixture-csrf"
        self.headers={"X-CSRF-Token":"fixture-csrf"}

    def post(self,action,body,headers=None):
        return self.client.post("/api/v1/import-jobs/"+BATCH+"/"+action,
                                json=body,headers=self.headers if headers is None else headers)

    @patch.object(api,"call")
    def test_admin_and_csrf_required(self,call):
        self.assertEqual(self.post("enqueue",{},headers={}).status_code,403)
        self.user={"id":7,"role":"viewer"}
        self.assertEqual(self.post("enqueue",{}).status_code,403)
        self.assertEqual(self.client.get("/api/v1/import-jobs").status_code,403)
        call.assert_not_called()
        self.connect.assert_not_called()

    @patch.object(api,"call")
    def test_actor_from_session_and_strict_plan(self,call):
        call.return_value=[[{"batch_sha256":BATCH,"phase":"apply","state":"queued"}]]
        self.assertEqual(self.post("approve",{"plan_sha256":PLAN,"actor":8}).status_code,400)
        self.assertEqual(self.post("approve",{"plan_sha256":"bad"}).status_code,400)
        result=self.post("approve",{"plan_sha256":PLAN})
        self.assertEqual(result.status_code,202)
        call.assert_called_once_with(self.connect.return_value,"rakurs_import_job_mutate",
                                     (7,BATCH,"approve",PLAN),1)
        self.assertEqual(result.headers["Cache-Control"],"no-store")

    @patch.object(api,"call")
    def test_pagination_and_hidden_credentials(self,call):
        job={"batch_sha256":BATCH,"phase":"approval","state":"waiting","plan_sha256":PLAN}
        events=[{"id":i,"created_utc":datetime(2025,1,1)} for i in range(1,102)]
        call.return_value=[[job],[],events]
        response=self.client.get("/api/v1/import-jobs/"+BATCH+"?after=0")
        self.assertEqual(response.status_code,200)
        self.assertEqual(len(response.json["events"]),100)
        self.assertEqual(response.json["next_after"],100)
        self.assertEqual(response.json["job"]["plan_sha256"],PLAN)
        self.assertEqual(response.json["events"][0]["created_utc"],"2025-01-01T00:00:00Z")
        call.assert_called_once_with(self.connect.return_value,"rakurs_import_job_read",(7,BATCH,0),3)
        self.assertEqual(self.client.get("/api/v1/import-jobs/"+BATCH+"?after=-1").status_code,400)

    @patch.object(api,"call")
    def test_errors_are_bounded(self,call):
        call.side_effect=pymysql.MySQLError(1644,"STALE_APPROVAL")
        self.assertEqual(self.post("approve",{"plan_sha256":PLAN}).status_code,409)
        call.side_effect=RuntimeError("private credential")
        response=self.post("retry",{})
        self.assertEqual(response.status_code,503)
        self.assertNotIn("private credential",response.get_data(as_text=True))

    @patch.object(api,"call",return_value=[[],[],[]])
    def test_missing_job(self,call):
        self.assertEqual(self.client.get("/api/v1/import-jobs/"+BATCH).status_code,404)


if __name__=="__main__":
    unittest.main()
