"""V169: exercise the coverage SQL on relational fixtures, including sparse rules.

SQLite translates only MySQL syntax/functions, not the evidence predicates.
The actual MySQL query still requires candidate preflight on the site.
"""
import json
from rakurs_sqlite_json import install_identity_variants
import sqlite3
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import app as m

NOW="2026-12-10 12:00:00.000000"
STAMP="2026-12-10 11:59:30.000000"

class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.create_function("UTC_TIMESTAMP",1,lambda precision: NOW)
        self.db.create_function("TIMESTAMPDIFF",3,lambda unit,a,b:
            int((datetime.fromisoformat(b)-datetime.fromisoformat(a)).total_seconds()) if a else None)
        self.db.create_function("JSON_EXTRACT",2,lambda raw,path:
            (json.loads(raw).get("word_offsets") or [None])[-1] if raw else None)
        self.db.create_function("JSON_UNQUOTE",1,lambda v:v)
        self.db.executescript("""
          CREATE TABLE rakurs_modbus_fields(id INTEGER PRIMARY KEY,field_key TEXT,group_name TEXT,
            field_name TEXT,platform TEXT,unit TEXT,registers_json TEXT,derived INT,verified INT);
          CREATE TABLE rakurs_devices(id INTEGER PRIMARY KEY,kind TEXT,serial_number TEXT);
          CREATE TABLE rakurs_parallel_members(device_id INT,member_kind TEXT,member_verified INT,transport_verified INT,modbus_address INT);
          CREATE TABLE rakurs_decoder_bindings(device_id INT,field_id INT,signal_id INT,enabled INT,serial_number TEXT,
            mapping_revision TEXT,function_code INT,start_address INT,word_count INT,rule_json TEXT);
          CREATE TABLE rakurs_modbus_field_samples(device_id INT,field_id INT,observed_at_utc TEXT,
            value_decimal REAL,value_text TEXT,quality TEXT,ingest_source TEXT);
          CREATE TABLE rakurs_decoded_evidence(device_id INT,field_id INT,observed_at_utc TEXT,mapping_revision TEXT,
            signal_id INT,poll_id INT,frame_id INT);
          CREATE TABLE rakurs_modbus_poll_runs(id INT,device_id INT,slave_id INT,transport TEXT,
            ingest_source TEXT,status TEXT,quality TEXT,request_count INT,response_count INT,exception_count INT);
          CREATE TABLE rakurs_modbus_frames(id INT,poll_id INT,device_id INT,status TEXT,function_code INT,
            captured_at_utc TEXT,start_address INT,requested_count INT);
          CREATE TABLE rakurs_modbus_poll_fingerprints(poll_id INT);
          INSERT INTO rakurs_modbus_fields VALUES(1,'test_field','Info','Field','sensor','W','[11,15]',0,0);
          INSERT INTO rakurs_devices VALUES(1,'inverter','serial');
          INSERT INTO rakurs_parallel_members VALUES(1,'physical',1,1,1);
          INSERT INTO rakurs_decoder_bindings VALUES(1,1,NULL,1,'serial','rev',3,11,2,'{"word_offsets":[0,4]}');
          INSERT INTO rakurs_modbus_poll_runs VALUES(10,1,1,'gateway','rakurs_full_scan','complete','good',1,1,0);
          INSERT INTO rakurs_modbus_poll_fingerprints VALUES(10);
        """)
        install_identity_variants(self.db)
        self.db.execute("INSERT INTO rakurs_modbus_field_samples VALUES(1,1,?,0,NULL,'good','rakurs_verified_decoder')",(STAMP,))
        self.db.execute("INSERT INTO rakurs_decoded_evidence VALUES(1,1,?,'rev',NULL,10,20)",(STAMP,))
        self.db.execute("INSERT INTO rakurs_modbus_frames VALUES(20,10,1,'ok',3,?,11,5)",(STAMP,))

    def query(self,sql,params=()):
        sql=sql.replace("FORCE INDEX (PRIMARY)","").replace("%s","?").replace("<=>","IS")
        sql=sql.replace("TIMESTAMPDIFF(SECOND,","TIMESTAMPDIFF('SECOND',")
        return [dict(r) for r in self.db.execute(sql,params)]

    def observe(self):
        with patch.object(m,"rows",self.query):
            result=m.latest_modbus_fields(1)
        self.assertEqual(len(result),1)
        coverage=m.modbus_coverage(result)
        return result[0],coverage

    def test_valid_zero_and_provenance(self):
        row,c=self.observe()
        self.assertEqual(row["value_decimal"],0)
        self.assertEqual(row["evidence_poll_id"],10)
        self.assertEqual(row["evidence_frame_id"],20)
        self.assertEqual(row["evidence_raw_source"],"rakurs_full_scan")
        self.assertEqual(c["fresh"],1)

    def test_approved_variant_keeps_zero_and_actual_revision(self):
        self.db.execute("UPDATE rakurs_decoder_bindings SET identity_variants_json=?",
                        (json.dumps([{"base_revision":"rev","mapping_revision":"C062"}]),))
        self.db.execute("UPDATE rakurs_decoded_evidence SET mapping_revision='C062'")
        row,coverage=self.observe()
        self.assertEqual(coverage["verified"],1)
        self.assertEqual(row["evidence_mapping_revision"],"C062")
        self.assertEqual(row["value_decimal"],0)
        self.db.execute("UPDATE rakurs_decoder_bindings SET mapping_revision='changed'")
        self.assertEqual(self.observe()[1]["unverified"],1)

    def test_both_sources_allowed(self):
        self.db.execute("UPDATE rakurs_modbus_poll_runs SET ingest_source='rakurs_poll_worker'")
        self.assertEqual(self.observe()[1]["verified"],1)

    def test_bad_provenance_preserves_latest(self):
        for sql in (
            "DELETE FROM rakurs_modbus_poll_fingerprints",
            "UPDATE rakurs_modbus_poll_runs SET slave_id=2",
            "UPDATE rakurs_modbus_poll_runs SET response_count=0",
            "UPDATE rakurs_modbus_poll_runs SET ingest_source='simulation'",
            "UPDATE rakurs_modbus_frames SET device_id=2",
            "UPDATE rakurs_modbus_frames SET poll_id=11",
            "UPDATE rakurs_modbus_frames SET captured_at_utc='2026-12-10 11:59:29.000000'",
            "UPDATE rakurs_modbus_frames SET function_code=4",
            "UPDATE rakurs_modbus_frames SET requested_count=4",
            "UPDATE rakurs_decoder_bindings SET mapping_revision='other'",
        ):
            with self.subTest(sql=sql):
                self.db.execute("SAVEPOINT sample")
                self.db.execute(sql)
                row,c=self.observe()
                self.assertEqual(c["verified"],0)
                self.assertEqual(c["unverified"],1)
                self.assertEqual(row["value_decimal"],0)
                self.db.execute("ROLLBACK TO sample")
                self.db.execute("RELEASE sample")

    def test_newest_unverified_not_replaced(self):
        newer="2026-12-10 11:59:50.000000"
        self.db.execute("INSERT INTO rakurs_modbus_field_samples VALUES(1,1,?,17,NULL,'good','legacy')",(newer,))
        row,c=self.observe()
        self.assertEqual(row["value_decimal"],17)
        self.assertEqual(c["unverified"],1)

    def test_future_timestamp_not_verified(self):
        future="2026-12-10 12:00:00.100000"
        for table,col in (("rakurs_modbus_field_samples","observed_at_utc"),
                          ("rakurs_decoded_evidence","observed_at_utc"),
                          ("rakurs_modbus_frames","captured_at_utc")):
            self.db.execute(f"UPDATE {table} SET {col}=?",(future,))
        row,c=self.observe()
        self.assertEqual(row["age_seconds"],-1)
        self.assertEqual(c["unverified"],1)

    def test_loss_reason_precedes_generic_derived_and_pack_not_absolute(self):
        d=dict(model="SUN-20K-SG05LP3-EU-SM2",slot_no=1,device_key="deye_inverter_1",
               kind="inverter",member_verified=1,transport_verified=1)
        rows=[dict(field_key="p3_0142",derived=1,coverage_state="missing"),
              dict(field_key="p3_0253",group_name="Battery 1",coverage_state="missing")]
        self.assertEqual(m.annotate_modbus_availability(rows,d),
                         {"loss_calculation_unverified":1,"extended_battery_unavailable":1})
        self.assertIn("Немає підтверджених даних",rows[1]["missing_reason_uk"])

if __name__=="__main__":
    unittest.main()
