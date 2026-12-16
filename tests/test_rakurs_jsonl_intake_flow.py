"""Integration checks for the read-only JSONL intake API, with synthetic fixtures."""
import hashlib
import json
import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from flask import Flask, g
from deploy.rakurs.standalone import jsonl_intake as intake


class IntakeFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict("os.environ", {"RAKURS_JSONL_INBOX": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        self.role = "admin"
        self.queries = []
        app = Flask(__name__)
        app.config.update(TESTING=True, SECRET_KEY="synthetic-test-secret",
                          MAX_CONTENT_LENGTH=65536)

        @app.before_request
        def fake_auth():
            g.rakurs_user = {"id": 1, "role": self.role}

        def rows(sql, params):
            self.queries.append((sql, params))
            self.assertTrue(sql.startswith("SELECT "))
            return [{"device_id": 1, "signal_id": 1,
                     "observed_at_utc": datetime(2026, 1, 1),
                     "value_decimal": Decimal("1.25")}]

        intake.register(app, rows=rows)
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["csrf"] = "synthetic"
        self.data = (json.dumps({"format": intake.AUDIT_FORMAT, "device_id": 1,
                                "signal_id": 1, "observed_at_utc": "2026-01-01T00:00:00.000000Z",
                                "value_decimal": "1.25"}) + "\n").encode()
        self.digest = hashlib.sha256(self.data).hexdigest()
        self.endpoint = "/api/v1/jsonl-intake/" + self.digest + "/reconcile"

    def upload(self):
        return self.client.post("/api/v1/jsonl-intake", data=self.data,
                                content_type="application/x-ndjson",
                                headers={"X-CSRF-Token": "synthetic",
                                         "X-File-SHA256": self.digest,
                                         "X-File-Name": "synthetic.jsonl"})

    def test_complete_flow(self):
        self.assertEqual(self.upload().status_code, 201)
        self.assertEqual(self.client.get("/api/v1/jsonl-intake").status_code, 200)
        response = self.client.get(self.endpoint)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.json["matched"], 1)
        self.assertEqual(response.json["database_writes"], 0)
        self.assertFalse(response.json["import_available"])
        self.assertEqual(len(self.queries), 1)
        self.assertEqual(self.upload().status_code, 409)

    def test_viewer_and_missing_file_denied(self):
        self.assertEqual(self.client.get(self.endpoint).status_code, 404)
        self.role = "viewer"
        self.assertEqual(self.client.get(self.endpoint).status_code, 403)
        self.assertEqual(self.queries, [])

    def test_modified_file_never_reaches_database(self):
        self.assertEqual(self.upload().status_code, 201)
        (self.root / self.digest / "source.jsonl").write_bytes(b'{}\n')
        self.assertEqual(self.client.get(self.endpoint).status_code, 422)
        self.assertEqual(self.queries, [])

    def test_symlink_not_followed(self):
        self.assertEqual(self.upload().status_code, 201)
        source = self.root / self.digest / "source.jsonl"
        source.unlink()
        target = self.root / "outside.jsonl"
        target.write_bytes(self.data)
        source.symlink_to(target)
        self.assertNotEqual(self.client.get(self.endpoint).status_code, 200)
        self.assertEqual(self.queries, [])

    def test_invalid_digest_never_reaches_database(self):
        self.assertEqual(self.client.get("/api/v1/jsonl-intake/invalid/reconcile").status_code, 400)
        self.assertEqual(self.queries, [])


if __name__ == "__main__":
    unittest.main()
