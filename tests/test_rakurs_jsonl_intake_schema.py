"""Schema metadata and API authorization tests: no database or real data."""
import hashlib
import tempfile
import unittest
from unittest.mock import patch

from flask import Flask, g, request
from deploy.rakurs.standalone import jsonl_intake as intake


class SchemaTests(unittest.TestCase):
    def test_complete_metadata(self):
        calls = []
        def rows(sql, params):
            calls.append((sql, params))
            return [{"table_name": name, "column_name": col, "engine": "InnoDB"}
                    for name, cols in intake.ARCHIVE_COLUMNS.items() for col in cols]
        report = intake.archive_schema_report(rows)
        self.assertEqual(report["visible"], report["expected"])
        self.assertEqual(report["database_writes"], 0)
        self.assertFalse(report["import_available"])
        self.assertEqual(report["record_validation"], "not_performed")
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][0].startswith("SELECT "))
        self.assertEqual(set(calls[0][1]), set(intake.ARCHIVE_COLUMNS))

    def test_partial_metadata(self):
        report = intake.archive_schema_report(lambda *_: [
            {"table_name": "rakurs_devices", "column_name": "id", "engine": "InnoDB"},
        ])
        tables = {row["table"]: row for row in report["tables"]}
        self.assertEqual(tables["rakurs_devices"]["state"], "incompatible")
        self.assertEqual(tables["rakurs_samples"]["state"], "not_visible")
        self.assertEqual(report["visible"], 0)


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY="synthetic-test-secret",
                               MAX_CONTENT_LENGTH=65536)
        self.role = "viewer"
        self.queries = []
        @self.app.before_request
        def fake_auth():
            g.rakurs_user = {"id": 1, "role": self.role}
        def rows(sql, params):
            self.queries.append(sql)
            return []
        intake.register(self.app, rows=rows)
        self.client = self.app.test_client()

    def test_viewer_denied_before_query_or_upload(self):
        self.assertEqual(self.client.get("/api/v1/jsonl-intake/schema").status_code, 403)
        self.assertEqual(self.client.get("/api/v1/jsonl-intake").status_code, 403)
        self.assertEqual(self.client.post("/api/v1/jsonl-intake", data=b"{}").status_code, 403)
        self.assertEqual(self.queries, [])

    def test_admin_schema_is_read_only(self):
        self.role = "admin"
        response = self.client.get("/api/v1/jsonl-intake/schema")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertFalse(response.json["import_available"])
        self.assertEqual(len(self.queries), 1)

    def test_admin_requires_csrf(self):
        self.role = "admin"
        response = self.client.post("/api/v1/jsonl-intake", data=b"{}")
        self.assertEqual(response.status_code, 403)

    def test_intake_over_default_limit_uses_private_fs_only(self):
        self.role = "admin"
        with self.client.session_transaction() as sess:
            sess["csrf"] = "synthetic"
        data = b'{"example":"'+b'x'*70000+b'"}\n'
        digest = hashlib.sha256(data).hexdigest()
        headers = {"X-CSRF-Token": "synthetic", "X-File-SHA256": digest,
                   "X-File-Name": "synthetic.jsonl"}
        with tempfile.TemporaryDirectory() as root, patch.dict(
                "os.environ", {"RAKURS_JSONL_INBOX": root}):
            result = self.client.post("/api/v1/jsonl-intake", data=data,
                                      content_type="application/x-ndjson", headers=headers)
            self.assertEqual(result.status_code, 201, result.get_data(as_text=True))
            self.assertEqual(result.json["receipt"]["state"], "received_only")
            self.assertEqual(self.client.post("/api/v1/jsonl-intake", data=data,
                             content_type="application/x-ndjson", headers=headers).status_code, 409)
            self.assertEqual(self.client.get("/api/v1/jsonl-intake").json["receipts"][0]["sha256"], digest)
            self.assertEqual(self.queries, [])


if __name__ == "__main__":
    unittest.main()
