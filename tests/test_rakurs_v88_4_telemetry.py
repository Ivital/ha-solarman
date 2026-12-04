"""Remaining telemetry profile and read-only atomic frame evidence tests."""
import json
from pathlib import Path
import sys
import unittest
from decimal import Decimal
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone.commission_v88_4_telemetry import definitions
from standalone.commission_v88_bulk import definitions as prior
from standalone.verified_decode import decode_words
from standalone.review_v88_4_evidence import words_for, signed32, ac_reports

class RemainingTelemetryTests(unittest.TestCase):
    def test_catalog_and_no_override(self):
        catalog=json.loads((ROOT/"deploy/rakurs/modbus_full_catalog.json").read_text())
        fields={f["key"]:f for f in catalog["field_definitions"]}
        profile=definitions()
        self.assertEqual(len(profile),12)
        self.assertEqual(len({f["field_key"] for f in profile}),12)
        self.assertFalse({f["field_key"] for f in profile}&{f["field_key"] for f in prior()})
        for f in profile:
            c=fields[f["field_key"]]
            self.assertEqual(f["name"],c["name"])
            self.assertEqual(f["unit"],c["unit"])
            self.assertIn(f["addresses"],c["register_sets"])
            self.assertIsNone(f["signal_key"])
    def test_explicit_transforms(self):
        rules={f["field_key"]:f["rule"] for f in definitions()}
        self.assertEqual(decode_words([0xff9c,0xffff],rules["p3_0219"])[0],Decimal(-100))
        self.assertEqual(decode_words([1234],rules["p3_0229"])[0],Decimal("123.4"))
        self.assertEqual(decode_words([65535],rules["p3_0230"])[2],"sentinel")
        self.assertEqual(decode_words([0x0203],rules["p3_0011"])[1],"2")
        self.assertEqual(decode_words([0x0203],rules["p3_0012"])[1],"3")
        self.assertEqual(decode_words([0x0213],rules["p3_0012"])[2],"unknown_enum")
    def test_atomic_evidence(self):
        f=dict(start_address=604,words=[0]*105)
        self.assertEqual(words_for(f,[604,708]),[0,0])
        self.assertIsNone(words_for(f,[603,604]))
        self.assertIsNone(words_for(f,[708,709]))
        self.assertEqual(signed32(0xff9c,0xffff),-100)
        for address,value in [(625,1100),(636,0xff9c),(694,0xffff),(653,1000)]:
            f["words"][address-604]=value
        result=ac_reports(f)
        self.assertEqual(result["grid"][3],1100)
        self.assertEqual(result["output"][3],-100)
        self.assertEqual(result["load"][3],1000)
        self.assertEqual(result["local_balance_w"],0)
        self.assertIsNone(ac_reports(dict(start_address=604,words=[0]*100)))

if __name__=="__main__":
    unittest.main()
