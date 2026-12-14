import unittest
from datetime import datetime,timedelta
from decimal import Decimal
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone.gen_history import point,FIELDS,combine,archive_frame,load_history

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
    def test_archive_identity_variant_predicate(self):
        devices=[{"id":i,"kind":"inverter","slot_no":i,"member_verified":1,"transport_verified":1}
                 for i in (1,2)]
        rows=[dict(self.row("0.5","h"),device_id=1,field_key="v1053_0512"),
              dict(self.row("5161.8","h"),device_id=2,field_key="v1053_0512"),
              dict(self.row("29.1","V"),device_id=1,field_key="p3_0213"),
              dict(self.row("99","V"),device_id=2,field_key="p3_0213",evidence_verified=0)]
        def read_rows(sql,params):
            self.assertIn("e.mapping_revision=b.mapping_revision OR COALESCE(JSON_CONTAINS(b.identity_variants_json,JSON_OBJECT('base_revision',b.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1",sql)
            self.assertIn("e.signal_id <=> b.signal_id",sql)
            self.assertIn("e.observed_at_utc=m.observed_at_utc",sql)
            self.assertIn("b.enabled=1 AND b.serial_number=d.serial_number",sql)
            self.assertIn("rakurs_modbus_poll_fingerprints",sql)
            return rows
        result=archive_frame(read_rows,devices,self.lo,"prior")
        self.assertEqual(result[1]["generator_l1_voltage"]["value_decimal"],Decimal("29.1"))
        self.assertNotIn("generator_l1_voltage",result[2])
        self.assertEqual(result[1]["generator_total_hours"]["value_decimal"]+result[2]["generator_total_hours"]["value_decimal"],Decimal("5162.3"))

    def test_history_identity_variant_predicate(self):
        test=self
        class Cursor:
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def execute(self,sql,params=()):
                if sql.startswith("START TRANSACTION"):
                    self.rows=[]
                elif "UTC_TIMESTAMP(6) AS utc" in sql:
                    self.rows=[{"utc":test.hi}]
                else:
                    test.assertIn("e.mapping_revision=z.mapping_revision OR COALESCE(JSON_CONTAINS(z.identity_variants_json,JSON_OBJECT('base_revision',z.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1",sql)
                    test.assertIn("e.signal_id <=> z.signal_id",sql)
                    test.assertIn("e.observed_at_utc=m.observed_at_utc",sql)
                    test.assertIn("z.serial_number=%s",sql)
                    test.assertIn("rakurs_modbus_poll_fingerprints",sql)
                    test.assertEqual(params[2],1)
                    self.rows=[dict(test.row("29.1","V"),bucket_no=0)]
            def fetchall(self): return self.rows
        class DB:
            def cursor(self): return Cursor()
            def rollback(self): pass
            def close(self): pass
        devices=[{"id":i,"kind":"inverter","slot_no":i,"member_verified":1,"transport_verified":1,
                  "device_key":f"deye_inverter_{i}","serial_number":f"serial-{i}"} for i in (1,2)]
        result=load_history(DB,devices,"generator_l1_voltage",self.lo,self.hi)
        self.assertEqual(result["state"],"available")
        self.assertEqual(result["buckets"][0]["value"]["value_decimal"],Decimal("29.1"))
        self.assertEqual(result["source_policy"],"master_only")

    def test_catalog(self):
        self.assertEqual(len(FIELDS),12)

if __name__=="__main__":
    unittest.main()
