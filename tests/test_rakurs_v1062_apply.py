import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import rakurs_v1062_apply as recovery


def manifest():
    rows=[]
    for name,n in recovery.COUNTS.items():
        for i in range(n):
            k=len(rows)
            rows.append(dict(device=1,field_id=k+1,at_utc="2026-12-05 11:00:00",
                frame=(i%36)+100 if name=="proposed_same_profile" else k+1000,
                signal_id=k+1 if name=="proposed_same_profile" and i<332 else None,
                classification=name,write_authorized=False))
    return rows


class RecoveryManifestTests(unittest.TestCase):
    def load(self,rows,*,complete=True,expected=None):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/"manifest.log"
            p.write_text("\n".join("V1062_MANIFEST_ROW "+json.dumps(r) for r in rows)
                +("\nV1062_MANIFEST_AUDIT=COMPLETE\n" if complete else "\n"),encoding="utf-8")
            with patch.object(recovery,"DIGEST",expected or recovery.digest(rows)):
                return recovery.load_manifest(p)

    def test_scope(self):
        rows=self.load(manifest())
        self.assertEqual(len(rows),350)
        self.assertEqual(sum(r["signal_id"] is not None for r in rows),332)
        self.assertEqual(len({r["frame"] for r in rows}),36)

    def test_digest_mismatch(self):
        with self.assertRaises(ValueError):
            self.load(manifest(),expected="0"*64)

    def test_incomplete(self):
        with self.assertRaises(ValueError):
            self.load(manifest(),complete=False)

    def test_duplicate_key(self):
        rows=manifest()
        rows[1]["field_id"]=rows[0]["field_id"]
        with self.assertRaises(ValueError):self.load(rows)

    def test_unexpected_authorization(self):
        rows=manifest()
        rows[0]["write_authorized"]=True
        with self.assertRaises(ValueError):self.load(rows)

    def test_duplicate_signal(self):
        rows=manifest()
        chosen=[r for r in rows if r["classification"]=="proposed_same_profile"]
        chosen[1]["signal_id"]=chosen[0]["signal_id"]
        with self.assertRaises(ValueError):self.load(rows)

    def test_receipt_exclusive(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/"receipt.json"
            recovery.save_receipt(p,{"state":"precommit"})
            with self.assertRaises(FileExistsError):
                recovery.save_receipt(p,{"state":"replacement"})
            self.assertEqual(json.loads(p.read_text()),{"state":"precommit"})

    def test_exact_value(self):
        self.assertTrue(recovery.exact_value("1.000","1"))
        self.assertTrue(recovery.exact_value(None,None))
        self.assertFalse(recovery.exact_value(None,"0"))
        self.assertFalse(recovery.exact_value("0.001","0"))


if __name__=="__main__":unittest.main()
