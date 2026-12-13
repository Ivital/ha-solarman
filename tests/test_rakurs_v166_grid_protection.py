"""Grid protection archive settings: proof, scope and pair comparison."""
import sys
from pathlib import Path
from datetime import datetime,timedelta
from decimal import Decimal
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.app import grid_protection_fields, grid_protection_comparisons


def row(key,address,value,unit,age=0,**overrides):
    data=dict(field_key=key,binding_active=1,physical_verified=1,binding_fc=3,
              binding_start=address,binding_count=1,binding_offsets=None,
              registers_json=[address],unit=unit,value_decimal=value if unit is not None else None,
              value_text=value if unit is None else None,age_seconds=age,
              observed_at_utc=datetime(2026,12,13,22,0)-timedelta(seconds=age),
              evidence_poll_id=1,evidence_frame_id=2,evidence_mapping_revision="a"*64)
    return {**data,**overrides}


class GridProtectionTest(unittest.TestCase):
    def test_binding_and_age(self):
        base=row("p3_0101",180,"60","s",600)
        self.assertEqual(grid_protection_fields([base])["180"]["state"],"fresh")
        self.assertEqual(grid_protection_fields([{**base,"age_seconds":601}])["180"]["state"],"archived")
        for overrides in (dict(physical_verified=0),dict(binding_active=0),
                          dict(binding_fc=4),dict(binding_start=181,registers_json=[181]),
                          dict(age_seconds=-1),dict(value_decimal="NaN"),dict(value_decimal="60.5"),
                          dict(evidence_frame_id=None),dict(unit="V")):
            value=grid_protection_fields([{**base,**overrides}])["180"]
            self.assertIsNone(value["value"])
            self.assertIsNone(value["frame_id"])
        self.assertEqual(grid_protection_fields([base,base])["180"]["state"],"ambiguous")
        self.assertEqual(grid_protection_fields([])["180"]["state"],"missing")

    def test_exact_pair_and_raw_context(self):
        a=grid_protection_fields([row("p3_0055",138,"0000",None),row("p3_0101",180,"60","s")])
        b=grid_protection_fields([row("p3_0055",138,"0000",None),row("p3_0101",180,"61","s",15)])
        pair=grid_protection_comparisons({"1":a,"2":b})
        self.assertEqual(pair["138"]["state"],"equal")
        self.assertEqual(pair["180"]["state"],"different")
        self.assertEqual(pair["180"]["capture_skew_seconds"],15)
        self.assertEqual(pair["185"]["state"],"unavailable")
        self.assertEqual(grid_protection_comparisons({"1":a})["180"]["state"],"unavailable")
        self.assertEqual(a["138"]["value"],"0000")
        self.assertEqual(a["180"]["value"],Decimal("60"))
        self.assertIsNone(grid_protection_fields([row("p3_0055",138,"xyz",None)])["138"]["value"])


if __name__=="__main__":
    unittest.main()
