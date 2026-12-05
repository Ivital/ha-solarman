"""Signed PF rule migration, strict identity and historical provenance."""
import sys
from pathlib import Path
import unittest
from decimal import Decimal
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone.commission_v88_5_signed_pf import OLD,NEW,revised,EXPECTED
from standalone.verified_decode import rule_revision,decode_words,decode_binding

def binding(device=1,rule=OLD):
    serial=EXPECTED[device]
    identity={str(a):a for a in (3,4,5,6,7,11)}
    return dict(device_id=device,field_id=180,serial_number=serial,signal_id=None,
                field_unit="%",function_code=3,start_address=621,word_count=1,enabled=1,
                identity_words_json=identity,rule_json=rule,
                mapping_revision=rule_revision(rule,identity,serial,3,621,1))

class SignedPFTests(unittest.TestCase):
    def test_observed_words(self):
        for raw,value in [(65145,"-39.1"),(65268,"-26.8"),(64536,"-100.0"),(1000,"100.0"),(0,"0")]:
            with self.subTest(raw=raw):
                self.assertEqual(decode_words([raw],NEW),(Decimal(value),None,"good"))
        for raw in (1001,64535,32768):
            self.assertEqual(decode_words([raw],NEW)[2],"out_of_range")

    def test_revision_and_identity(self):
        b=binding()
        n=revised(b)
        self.assertNotEqual(n["mapping_revision"],b["mapping_revision"])
        self.assertEqual(b["rule_json"],OLD)
        self.assertEqual(n["identity_words_json"],b["identity_words_json"])
        self.assertEqual(revised(n),n)
        frame=dict(status="ok",quality="good",ingest_source="rakurs_full_scan",
                   serial_number=b["serial_number"],device_id=1,function_code=3,
                   start_address=604,words=[0]*105)
        frame["words"][17]=65145
        result=decode_binding(n,frame,b["identity_words_json"])
        self.assertEqual(result["value_decimal"],Decimal("-39.1"))
        self.assertEqual(result["mapping_revision"],n["mapping_revision"])
        self.assertIsNone(decode_binding(n,frame,{}))
        self.assertEqual(decode_binding(b,frame,b["identity_words_json"])["state"],"out_of_range")

    def test_reject_unexpected_bindings(self):
        for change in (dict(signal_id=1),dict(serial_number="other"),dict(mapping_revision="0"*64),
                       dict(start_address=620),dict(enabled=0),dict(field_unit="W")):
            with self.subTest(change=change),self.assertRaises(ValueError):
                revised(dict(binding(),**change))

if __name__=="__main__":unittest.main()
