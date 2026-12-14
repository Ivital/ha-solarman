"""C062 exact identity variants preserve the canonical revision and archive semantics."""
import sys
from pathlib import Path
from datetime import datetime
import unittest
from decimal import Decimal
root=Path(__file__).resolve().parents[1]/"deploy/rakurs"
sys.path.insert(0,str(root))
sys.path.insert(0,str(root/"standalone/ops"))
from standalone.verified_decode import (decode_binding, rule_revision, approved_mapping_revisions,
                                        revision_filter, DecodeError)
from commission_c062_identity import candidate, EXPECTED

class IdentityVariantTest(unittest.TestCase):
    def setUp(self):
        serial=EXPECTED[1]
        words={str(k):k for k in (11,12,14,15,17,18,19,20)}
        words.update({str(k):int.from_bytes(serial[2*(k-3):2*(k-3)+2].encode(),"big") for k in range(3,8)})
        words["18"]=49248
        self.old=words
        self.new={**words,"18":49250}
        rule={"mode":"numeric","signed":True,"scale":"1","minimum":"-20000","maximum":"20000"}
        self.b={"device_id":1,"field_id":1,"enabled":1,"serial_number":serial,
                "function_code":3,"start_address":590,"word_count":1,
                "rule_json":rule,"identity_words_json":words,
                "mapping_revision":rule_revision(rule,words,serial,3,590,1)}
        self.f={"status":"ok","quality":"good","ingest_source":"rakurs_full_scan","serial_number":serial,
                "device_id":1,"function_code":3,"start_address":590,"words":[1181]}
        self.v=candidate(self.b,self.new,123,datetime(2026,12,14))
        self.enabled={**self.b,"identity_variants_json":[self.v]}
    def test_exact_old_and_new_have_distinct_revisions(self):
        self.assertIsNone(decode_binding(self.b,self.f,self.new))
        old=decode_binding(self.enabled,self.f,self.old)
        new=decode_binding(self.enabled,self.f,self.new)
        self.assertEqual(old["mapping_revision"],self.b["mapping_revision"])
        self.assertEqual(new["mapping_revision"],self.v["mapping_revision"])
        self.assertEqual(new["value_decimal"],Decimal(1181))
        self.assertEqual(old["value_decimal"],new["value_decimal"])
        self.assertEqual(approved_mapping_revisions(self.enabled),(self.b["mapping_revision"],self.v["mapping_revision"]))
        self.assertEqual(revision_filter("e.mapping_revision",self.enabled),
                         ("e.mapping_revision IN (%s,%s)",approved_mapping_revisions(self.enabled)))
        self.assertEqual(revision_filter("e.mapping_revision",self.b),
                         ("e.mapping_revision=%s",(self.b["mapping_revision"],)))
    def test_unknown_firmware_or_other_identity_word_rejected(self):
        self.assertIsNone(decode_binding(self.enabled,self.f,{**self.new,"18":49252}))
        self.assertIsNone(decode_binding(self.enabled,self.f,{**self.new,"19":999}))
        with self.assertRaises(ValueError):candidate(self.b,{**self.new,"19":999},123,datetime(2026,12,14))
        self.assertIsNone(decode_binding(self.enabled,{**self.f,"device_id":2},self.new))
    def test_variant_cannot_survive_rule_change_or_bad_hash(self):
        modified={**self.enabled,"rule_json":{**self.b["rule_json"],"scale":"0.1"}}
        with self.assertRaises(DecodeError):decode_binding(modified,self.f,self.new)
        modified={**self.enabled,"identity_variants_json":[{**self.v,"mapping_revision":"a"*64}]}
        with self.assertRaises(DecodeError):decode_binding(modified,self.f,self.new)
        obsolete={**self.enabled,"identity_variants_json":[{**self.v,"base_revision":"b"*64}]}
        self.assertIsNone(decode_binding(obsolete,self.f,self.new))

if __name__=="__main__":
    unittest.main()
