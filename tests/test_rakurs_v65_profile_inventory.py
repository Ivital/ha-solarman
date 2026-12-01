import sys
from pathlib import Path
import tempfile
import json
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from audit_profile_inventory import inventory, classify, CATALOG


class V65ProfileInventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report=inventory()

    def test_complete_catalog_identity_and_no_live_authorization(self):
        r=self.report
        self.assertEqual((r["field_count"],r["register_count"]),(624,815))
        self.assertEqual(r["pack_field_count"],380)
        self.assertEqual(sum(r["classification_counts"].values()),624)
        self.assertFalse(r["profile_verified"])
        self.assertFalse(r["live_ingest_allowed"])
        self.assertEqual(len({f["key"] for f in r["fields"]}),624)
        self.assertTrue(all(not f["profile_verified"] and not f["live_ingest_allowed"]
                            for f in r["fields"]))
        self.assertEqual(r["classification_counts"]["derived"],5)
        self.assertGreater(r["classification_counts"]["composite"],0)
        self.assertTrue(all(f["classification"]!="scalar_reference"
                            for f in r["fields"] if f["pack"] is not None))
        fields={f["key"]:f for f in r["fields"]}
        self.assertEqual(fields["p3_0004"]["definition"]["registers"],[3,4,5,6,7])
        self.assertEqual(fields["p3_0016"]["classification"],"restricted_numeric")
        self.assertIn("control_reference_only",fields["p3_0016"]["review_reasons"])

    def test_reject_catalog_drift(self):
        j=json.loads(CATALOG.read_text())
        j["field_definitions"][0]["registers"]=[999]
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"catalog.json"
            path.write_text(json.dumps(j))
            with self.assertRaisesRegex(ValueError,"register mismatch"):
                inventory(catalog_path=path)

    def test_nested_register_layouts_preserve_all_model_alternatives(self):
        from audit_profile_inventory import register_sets
        self.assertEqual(register_sets({"sensors":[{"registers":[[],[536]]},
                                                    {"registers":[527,528]}]}),
                         [[536],[527,528]])
        with self.assertRaises(ValueError):
            register_sets({"registers":[1,[2]]})

    def test_numeric_reference_conversion_is_explicit_and_never_falls_back(self):
        from audit_profile_inventory import decode_scalar_reference
        def decode(item,words,**kwargs):
            state,_=classify(item,{})
            return decode_scalar_reference({"definition":item,"classification":state},
                                           words,**kwargs)
        base={"rule":3,"registers":[516,517],"scale":.1}
        result=decode(base,[2,1])
        self.assertEqual(result["value"],"6553.8")
        self.assertFalse(result["live_ingest_allowed"])
        self.assertEqual(decode({"rule":2,"registers":[591],"scale":.01},[65535])["value"],"-0.01")
        self.assertEqual(decode({"rule":1,"registers":[100],"offset":1000,"scale":.1},[1250])["value"],"25.0")
        variants={"rule":1,"registers":[100],"scale":[.01,.1]}
        self.assertEqual(decode(variants,[5123])["state"],"variant_required")
        self.assertEqual(decode(variants,[5123],variant=0)["value"],"51.23")
        self.assertEqual(decode(variants,[5123],variant=1)["value"],"512.3")
        self.assertEqual(decode(dict(base,range={"min":1,"default":99}),[0,0])["state"],"raw_out_of_range")
        self.assertEqual(decode(dict(base,validation={"max":1,"default":99}),[2,1])["state"],"physical_out_of_range")
        self.assertEqual(decode(dict(base,lookup=[]),[2,1])["state"],"unsupported_reference")
        with self.assertRaises(ValueError):
            decode(base,[True,1])

    def test_classification_preserves_model_and_expression_limits(self):
        self.assertEqual(classify({"rule":1,"registers":[12],"scale":[.1,1]}, {})[0],
                         "model_dependent")
        self.assertEqual(classify({"rule":1,"registers":[12],"lookup":[]}, {})[0],
                         "transformed")
        self.assertEqual(classify({"rule":1,"sensors":[]}, {})[0],"composite")
        self.assertEqual(classify({"rule":5,"registers":[12]}, {})[0],"formatted")
        self.assertEqual(classify({"rule":2,"registers":[12]}, {"pack":1})[0],
                         "restricted_numeric")
        self.assertEqual(classify({"rule":1,"registers":[12],"scale":.1}, {})[0],
                         "scalar_reference")


if __name__=="__main__":
    unittest.main()
