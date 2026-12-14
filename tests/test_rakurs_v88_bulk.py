"""Isolated checks for the V88 additive profile and latest metadata projection."""
import json
from pathlib import Path
import sys
import unittest
from decimal import Decimal
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone import app
from standalone.commission_v88_bulk import definitions
from standalone.verified_decode import decode_words,dashboard_value

class BulkTests(unittest.TestCase):
    def test_catalog_and_layout(self):
        cat=json.loads((ROOT/"deploy/rakurs/modbus_full_catalog.json").read_text())
        fields={x["key"]:x for x in cat["field_definitions"]}
        profile=definitions()
        self.assertEqual(len(profile),113)
        self.assertEqual(len({f["field_key"] for f in profile}),len(profile))
        for f in profile:
            ref=fields[f["field_key"]]
            self.assertEqual(f["name"],ref["name"])
            self.assertEqual(f["unit"],ref["unit"])
            self.assertIn(f["addresses"],[sorted(s) for s in ref["register_sets"]])
            offsets=f["rule"].get("word_offsets",list(range(len(f["addresses"]))))
            self.assertEqual(offsets,[a-f["addresses"][0] for a in f["addresses"]])
            decode_words([0]*len(offsets),f["rule"])

    def test_semantics(self):
        p={f["field_key"]:f["rule"] for f in definitions()}
        self.assertEqual(decode_words([5840],p["p3_0019"])[0],Decimal("58.40"))
        self.assertEqual(decode_words([2359],p["p3_0066"])[1],"23:59")
        self.assertNotEqual(decode_words([2360],p["p3_0066"])[2],"good")
        self.assertEqual(decode_words([16],p["p3_0098"])[0],Decimal(1))
        self.assertEqual(decode_words([4],p["p3_0098"])[0],Decimal(0))
        self.assertEqual(decode_words([3392,3],p["p3_0010"])[0],Decimal(20000))
        self.assertEqual(decode_words([100,200,300],p["p3_0008"])[1],"00C8012C0064")
        self.assertEqual(dashboard_value(Decimal(20000),"W","кВт"),Decimal(20))

    def test_metadata_projection(self):
        data=[dict(field_key="p3_0004",value_decimal=None,value_text="2603200763",quality="good",observed_at_utc=None,ingest_source="rakurs_verified_decoder"),
              dict(field_key="p3_0151",value_decimal=None,value_text='{"raw":"0x00000000","bits":[]}',quality="good",observed_at_utc=None,ingest_source="rakurs_verified_decoder"),
              dict(field_key="p3_0180",value_decimal=Decimal("97.5"),value_text=None,quality="good",observed_at_utc=None,ingest_source="rakurs_verified_decoder",field_unit="%",binding_fc=3,binding_start=621,binding_count=1,binding_offsets=None,age_us=1000000)]
        data.append(dict(field_key="p3_0002",value_decimal=Decimal(1),value_text=None,quality="good",observed_at_utc=None,ingest_source="rakurs_verified_decoder",transport_unit_id=2))
        catalog=[dict(id=n,field_key=row["field_key"]) for n,row in enumerate(data,1)]
        with patch.object(app,"rows",side_effect=[catalog,data]) as query:
            values=app.physical_metadata_reports(2,["inverter_serial","inverter_alarm","grid_power_factor","inverter_address"])
        self.assertEqual(values["inverter_address"]["raw_value"],"Unit ID 2 · регістр 1: 1")
        self.assertEqual(values["inverter_serial"]["raw_value"],"2603200763")
        self.assertEqual(values["inverter_alarm"]["raw_value"],"0x00000000")
        self.assertEqual(values["grid_power_factor"]["unit"],"%")
        self.assertFalse(values["grid_power_factor"]["physical_pf_verified"])
        self.assertTrue(values["grid_power_factor"]["report_only"])
        self.assertTrue(values["inverter_serial"]["metadata_report"])
        self.assertEqual(query.call_count,2)
        self.assertEqual(query.call_args.args[1][:8],(2,1,2,2,2,3,2,4))
        self.assertIn("WHERE x.device_id=%s AND x.field_id=%s",query.call_args.args[0])
        self.assertIn("e.mapping_revision=b.mapping_revision",query.call_args.args[0])
        with patch.object(app,"rows") as query:
            self.assertEqual(app.physical_metadata_reports(1,["pv_power"]),{})
            query.assert_not_called()

if __name__=="__main__":
    unittest.main()
