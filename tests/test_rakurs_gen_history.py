import unittest
from datetime import datetime,timedelta
from decimal import Decimal
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone.gen_history import point,FIELDS,combine,archive_frame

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
    def test_source_policy(self):
        a=point("generator_power",self.row("2000","W"),self.lo,self.hi)
        b=point("generator_power",self.row("8000","W"),self.lo,self.hi)
        self.assertEqual(combine("generator_power",{"1":a,"2":b})["value_decimal"],Decimal(2))
        self.assertIsNone(combine("generator_power",{"2":b})["value_decimal"])
        a=point("generator_energy_total",self.row("5.5","kWh"),self.lo,self.hi)
        b=point("generator_energy_total",self.row("57.5","kWh"),self.lo,self.hi)
        result=combine("generator_energy_total",{"1":a,"2":b})
        self.assertEqual(result["value_decimal"],Decimal(63))
        self.assertIsNone(result["sample_at_utc"])
        self.assertEqual(len(result["sample_times_utc"]),2)
        self.assertIsNone(combine("generator_energy_total",{"1":a})["value_decimal"])
        self.assertIsNone(combine("generator_energy_total",{"1":a,"2":dict(b,sample_at_utc=self.lo+timedelta(seconds=121))})["value_decimal"])
    def test_archive_field_only_power(self):
        devices=[{"id":1,"kind":"inverter","slot_no":1,"member_verified":1,"transport_verified":1}]
        row=dict(self.row("1234","W"),device_id=1,field_key="p3_0219")
        def read_rows(sql,params):
            self.assertIn("rakurs_modbus_field_samples",sql)
            self.assertIn("rakurs_modbus_poll_fingerprints",sql)
            return [row]
        result=archive_frame(read_rows,devices,self.lo,"exact")[1]["generator_power"]
        self.assertEqual(result["value_decimal"],Decimal("1.234"))
        self.assertEqual(result["cursor_lag_us"],0)
        self.assertEqual(result["archive_evidence_state"],"recorded")
    def test_catalog(self):
        self.assertEqual(len(FIELDS),12)

if __name__=="__main__":
    unittest.main()
