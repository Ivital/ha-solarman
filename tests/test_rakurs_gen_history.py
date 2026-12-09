import unittest
from datetime import datetime,timedelta
from decimal import Decimal
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone.gen_history import point,FIELDS

class GeneratorHistoryTests(unittest.TestCase):
    def setUp(self):
        self.lo=datetime(2026,12,9,8)
        self.hi=self.lo+timedelta(minutes=5)
    def row(self,value,unit):
        return {"observed_at_utc":self.lo,"value_decimal":Decimal(value),"unit":unit,
                "quality":"good","ingest_source":"rakurs_verified_decoder","evidence_verified":1}
    def test_signed_power_and_zero(self):
        for value,expected in (("-1234",Decimal("-1.234")),("0",Decimal(0))):
            self.assertEqual(point("generator_power",self.row(value,"W"),self.lo,self.hi)["value_decimal"],expected)
    def test_status(self):
        for value in ("0","1"):
            self.assertEqual(point("generator_status",self.row(value,None),self.lo,self.hi)["state"],"recorded")
        self.assertEqual(point("generator_status",self.row("2",None),self.lo,self.hi)["state"],"missing")
    def test_invalid(self):
        r=self.row("29.1","V")
        for change in ({"evidence_verified":0},{"unit":"W"},{"quality":"bad"},{"observed_at_utc":self.hi},{"value_decimal":None}):
            self.assertIsNone(point("generator_l1_voltage",dict(r,**change),self.lo,self.hi)["value_decimal"])
    def test_catalog(self):
        self.assertEqual(len(FIELDS),12)

if __name__=="__main__":
    unittest.main()
