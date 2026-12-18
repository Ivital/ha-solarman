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
    def test_archive_device_queries(self):
        devices=[{"id":i,"kind":"inverter","slot_no":i,"member_verified":1,"transport_verified":1,
                  "device_key":f"deye_inverter_{i}","serial_number":f"serial-{i}"} for i in (1,2)]
        samples=[dict(self.row("1234","W"),device_id=1,field_key="p3_0219"),
                 dict(self.row("0.5","h"),device_id=1,field_key="v1053_0512"),
                 dict(self.row("5161.8","h"),device_id=2,field_key="v1053_0512"),
                 dict(self.row("29.1","V"),device_id=1,field_key="p3_0213"),
                 dict(self.row("99","V"),device_id=2,field_key="p3_0213",evidence_verified=0)]
        calls=[]
        catalog={f:i for i,(f,_,_) in enumerate(FIELDS.values(),1)}
        def read_rows(sql,params):
            if sql.startswith("SELECT id,field_key FROM rakurs_modbus_fields"):
                self.assertEqual(set(params),set(catalog))
                calls.append("catalog")
                return [{"id":i,"field_key":f} for f,i in catalog.items()]
            self.assertIn("x.device_id=%s AND x.field_id=%s AND x.observed_at_utc BETWEEN %s AND %s",sql)
            self.assertIn("ORDER BY x.observed_at_utc DESC LIMIT 1",sql)
            self.assertEqual(sql.count("FORCE INDEX (PRIMARY)"),len(catalog))
            self.assertNotIn("MAX(x.observed_at_utc)",sql)
            self.assertNotIn("x.quality=",sql)
            self.assertIn("e.mapping_revision=z.mapping_revision OR COALESCE(JSON_CONTAINS(z.identity_variants_json,JSON_OBJECT('base_revision',z.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1",sql)
            self.assertIn("e.signal_id <=> z.signal_id",sql)
            self.assertIn("e.observed_at_utc=m.observed_at_utc",sql)
            self.assertIn("z.enabled=1",sql)
            self.assertIn("z.serial_number=%s",sql)
            self.assertIn("rakurs_modbus_poll_fingerprints",sql)
            self.assertEqual(sql.count("UNION ALL"),len(catalog)-1)
            did=params[1]
            self.assertEqual(params[0],f"serial-{did}")
            self.assertEqual(params[1:],tuple(v for i in catalog.values() for v in (did,i,self.lo-timedelta(seconds=90),self.lo)))
            calls.append(did)
            return [r for r in samples if r["device_id"]==did]
        result=archive_frame(read_rows,devices,self.lo,"prior")
        self.assertEqual(calls,["catalog",1,2])
        self.assertEqual(result[1]["generator_power"]["value_decimal"],Decimal("1.234"))
        self.assertEqual(result[1]["generator_power"]["cursor_lag_us"],0)
        self.assertEqual(result[1]["generator_power"]["archive_evidence_state"],"recorded")
        self.assertEqual(result[1]["generator_l1_voltage"]["value_decimal"],Decimal("29.1"))
        self.assertNotIn("generator_l1_voltage",result[2])
        self.assertEqual(result[1]["generator_total_hours"]["value_decimal"]+result[2]["generator_total_hours"]["value_decimal"],Decimal("5162.3"))

    def test_archive_exact_and_prior_bounds(self):
        device={"id":1,"kind":"inverter","slot_no":1,"member_verified":1,"transport_verified":1,
                "device_key":"deye_inverter_1","serial_number":"serial-1"}
        for mode,age,expected in (("exact",0,True),("exact",1,False),("prior",90,True),("prior",91,False),("prior",-1,False)):
            with self.subTest(mode=mode,age=age):
                def read_rows(sql,params):
                    if sql.startswith("SELECT id,field_key FROM rakurs_modbus_fields"):
                        return [{"id":91,"field_key":"p3_0219"}]
                    self.assertEqual(params,("serial-1",1,91,self.lo if mode=="exact" else self.lo-timedelta(seconds=90),self.lo))
                    return [dict(self.row("0","W"),device_id=1,field_key="p3_0219",
                                 observed_at_utc=self.lo-timedelta(seconds=age))]
                result=archive_frame(read_rows,[device],self.lo,mode)
                self.assertEqual(bool(result),expected)
                if expected:
                    self.assertEqual(result[1]["generator_power"]["value_decimal"],Decimal(0))
                    self.assertEqual(result[1]["generator_power"]["cursor_lag_us"],age*1000000)
        self.assertEqual(archive_frame(lambda *a:self.fail("Unregistered query"),
                         [dict(device,member_verified=0)],self.lo,"prior"),{})

    def test_archive_missing_and_ambiguous_catalog(self):
        device={"id":1,"kind":"inverter","slot_no":1,"member_verified":1,"transport_verified":1,
                "device_key":"deye_inverter_1","serial_number":"serial-1"}
        self.assertEqual(archive_frame(lambda *args:[],[device],self.lo,"prior"),{})
        with self.assertRaisesRegex(ValueError,"Ambiguous GEN archive catalog"):
            archive_frame(lambda *args:[{"id":1,"field_key":"p3_0219"},
                                         {"id":2,"field_key":"p3_0219"}],[device],self.lo,"prior")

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
