"""JSONL intake tests use synthetic bytes and a temporary filesystem only."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploy.rakurs.standalone import jsonl_intake as intake


class IntakeTests(unittest.TestCase):
    def test_utf8_crlf_and_preserves_bytes(self):
        raw = b'\xef\xbb\xbf{"a":1}\r\n{"b":null}\r\n'
        result = intake.inspect_jsonl(raw)
        self.assertEqual(result["rows"], 2)
        self.assertEqual(result["sha256"], hashlib.sha256(raw).hexdigest())

    def test_invalid(self):
        for raw in (b"", b"\xff", b"[]\n", b"null\n", b"{}\n\n", b"{bad}\n",
                    b'{"x":1,"x":2}\n', b'{"x":NaN}\n'):
            with self.subTest(raw=raw), self.assertRaises(intake.InvalidFile):
                intake.inspect_jsonl(raw)

    def test_filename_rejects_paths(self):
        for name in ("../x.jsonl", "%2Ftmp%2Fx.jsonl", "x.sql", "a%00.jsonl"):
            with self.assertRaises(intake.InvalidFile):
                intake._filename(name)

    def test_storage_duplicate_quota(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = b'{"example":1}\n'
            receipt = dict(intake.inspect_jsonl(raw), received_at_utc="2026-01-01T00:00:00Z")
            self.assertTrue(intake._store(root, raw, receipt))
            self.assertEqual((root / receipt["sha256"] / "source.jsonl").read_bytes(), raw)
            self.assertFalse(intake._store(root, raw, receipt))
            self.assertEqual(intake._receipts(root), [receipt])
            raw2 = b'{"example":2}\n'
            with patch.object(intake, "MAX_FILES", 1):
                with self.assertRaises(intake.InvalidFile):
                    intake._store(root, raw2, dict(intake.inspect_jsonl(raw2),
                                                   received_at_utc="2026-01-02T00:00:00Z"))


if __name__ == "__main__":
    unittest.main()
