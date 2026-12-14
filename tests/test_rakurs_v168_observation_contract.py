"""V168: both commissioned raw sources, exact PV provenance and latest attempt."""
import re
import json
from rakurs_sqlite_json import install_identity_variants
import sqlite3
import sys
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import app as m


class ObservationContractTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        self.now=datetime.now(timezone.utc).replace(tzinfo=None)
        self.stamp=(self.now-timedelta(seconds=20)).isoformat(" ")
        self.devices=[dict(id=n,slot_no=n,device_key=f"deye_{n}",serial_number=f"sn{n}",
            modbus_address=n,member_verified=True,transport_verified=True) for n in (1,2)]
        self.db.executescript("""
          CREATE TABLE rakurs_modbus_poll_runs(id INTEGER PRIMARY KEY,device_id INTEGER,slave_id INTEGER,
            ingest_source TEXT,transport TEXT,status TEXT,quality TEXT,request_count INTEGER,
            response_count INTEGER,exception_count INTEGER,observed_at_utc TEXT,finished_at_utc TEXT,poll_uid TEXT);
          CREATE TABLE rakurs_modbus_poll_fingerprints(poll_id INTEGER PRIMARY KEY);
          CREATE TABLE rakurs_modbus_frames(id INTEGER PRIMARY KEY,poll_id INTEGER,device_id INTEGER,status TEXT,function_code INTEGER);
          CREATE TABLE rakurs_signals(id INTEGER PRIMARY KEY,signal_key TEXT);
          CREATE TABLE rakurs_samples(device_id INTEGER,signal_id INTEGER,observed_at_utc TEXT,
            quality TEXT,ingest_source TEXT,value_decimal REAL);
          CREATE TABLE rakurs_decoder_bindings(device_id INTEGER,signal_id INTEGER,field_id INTEGER,
            enabled INTEGER,serial_number TEXT,mapping_revision TEXT);
          CREATE TABLE rakurs_decoded_evidence(device_id INTEGER,field_id INTEGER,observed_at_utc TEXT,
            signal_id INTEGER,mapping_revision TEXT,poll_id INTEGER,frame_id INTEGER);
          CREATE TABLE rakurs_modbus_field_samples(device_id INTEGER,field_id INTEGER,
            observed_at_utc TEXT,quality TEXT,ingest_source TEXT,value_decimal REAL);
          INSERT INTO rakurs_signals VALUES(1,'pv_power');
        """)
        for n,source in [(1,"rakurs_full_scan"),(2,"rakurs_poll_worker")]:
            self.poll(n,n,source,self.stamp)
            self.db.execute("INSERT INTO rakurs_modbus_frames VALUES(?,?,?,'ok',3)",(10+n,n,n))
            self.db.execute("INSERT INTO rakurs_samples VALUES(?,1,?,'good','rakurs_verified_decoder',0)",(n,self.stamp))
            self.db.execute("INSERT INTO rakurs_decoder_bindings VALUES(?,1,9,1,?,'v1')",(n,f"sn{n}"))
            self.db.execute("INSERT INTO rakurs_decoded_evidence VALUES(?,9,?,1,'v1',?,?)",(n,self.stamp,n,10+n))
            self.db.execute("INSERT INTO rakurs_modbus_field_samples VALUES(?,9,?,'good','rakurs_verified_decoder',0)",(n,self.stamp))
        install_identity_variants(self.db)
        self.addCleanup(self.db.close)

    def poll(self,pid,device,source,stamp,status="complete",fingerprint=True,slave=None):
        good=status=="complete"
        self.db.execute("INSERT INTO rakurs_modbus_poll_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid,device,device if slave is None else slave,source,"gateway",status,"good" if good else "bad",
             1,int(good),0,stamp,stamp,f"poll_{pid}"))
        if fingerprint:
            self.db.execute("INSERT INTO rakurs_modbus_poll_fingerprints VALUES(?)",(pid,))

    def one(self,sql,params=()):
        sql=re.sub(r"FORCE INDEX\([^)]*\)","",sql).replace("STRAIGHT_JOIN","JOIN").replace("%s","?")
        row=self.db.execute(sql,params).fetchone()
        if row is None:
            return None
        value=dict(row)
        for k in ("observed_at_utc","finished_at_utc"):
            if value.get(k):
                value[k]=datetime.fromisoformat(value[k])
        return value

    def observations(self):
        with patch.object(m,"one",self.one),patch.object(m,"parallel_registered_devices",return_value=self.devices):
            return m.telemetry_observations()

    def latest(self,device=1):
        with patch.object(m,"one",self.one):
            return m.latest_physical_read(self.devices[device-1],self.now)

    def test_both_sources_and_measured_zero(self):
        result=self.observations()
        self.assertTrue(result["live_ready"])
        self.assertTrue(result["decoder_ready"])
        for n,d in enumerate(result["devices"],1):
            self.assertEqual(d["state"],"fresh")
            self.assertEqual(d["raw_poll_id"],n)
            self.assertEqual(d["decoded_poll_id"],n)
            self.assertEqual(d["decoded_frame_id"],10+n)
        self.assertEqual(result["devices"][0]["raw_source"],"rakurs_full_scan")

    def test_approved_master_variant_keeps_both_slots_ready(self):
        self.db.execute("UPDATE rakurs_decoder_bindings SET identity_variants_json=? WHERE device_id=1",
                        (json.dumps([{"base_revision":"v1","mapping_revision":"C062"}]),))
        self.db.execute("UPDATE rakurs_decoded_evidence SET mapping_revision='C062' WHERE device_id=1")
        self.assertTrue(self.observations()["live_ready"])
        self.db.execute("UPDATE rakurs_decoder_bindings SET mapping_revision='changed' WHERE device_id=1")
        result=self.observations()
        self.assertFalse(result["live_ready"])
        self.assertEqual(result["devices"][0]["state"],"raw_only")
        self.assertEqual(result["devices"][1]["state"],"fresh")

    def test_evidence_wrong_frame_or_device_not_fresh(self):
        self.db.execute("UPDATE rakurs_decoded_evidence SET frame_id=12 WHERE device_id=1")
        result=self.observations()
        self.assertFalse(result["live_ready"])
        self.assertEqual(result["devices"][0]["state"],"raw_only")

    def test_missing_fingerprint_not_confirmed(self):
        self.db.execute("DELETE FROM rakurs_modbus_poll_fingerprints WHERE poll_id=1")
        result=self.observations()
        self.assertFalse(result["devices"][0]["raw_fresh"])
        self.assertFalse(result["devices"][0]["decoded_fresh"])
        self.assertEqual(self.latest()["state"],"archive_unverified")

    def test_unapproved_source_and_wrong_unit_excluded(self):
        self.db.execute("UPDATE rakurs_modbus_poll_runs SET ingest_source='generated' WHERE id=1")
        self.db.execute("UPDATE rakurs_modbus_poll_runs SET slave_id=1 WHERE id=2")
        self.assertFalse(self.observations()["live_ready"])
        self.assertEqual(self.latest()["state"],"not_observed")
        self.assertEqual(self.latest(2)["state"],"not_observed")

    def test_latest_failed_attempt_not_hidden_by_success(self):
        newer=(self.now-timedelta(seconds=2)).isoformat(" ")
        self.poll(3,1,"rakurs_full_scan",newer,status="partial")
        latest=self.latest()
        self.assertEqual(latest["state"],"archived_read_failed")
        self.assertEqual(latest["last_poll"]["poll_id"],3)
        self.assertTrue(self.observations()["devices"][0]["raw_fresh"])

    def test_unknown_membership_does_not_probe(self):
        self.devices[0]["transport_verified"]=False
        with patch.object(m,"one",side_effect=AssertionError("must not query")):
            self.assertEqual(m.latest_physical_read(self.devices[0],self.now)["state"],"not_observed")

    def test_future_timestamp_not_recent(self):
        future=(self.now+timedelta(seconds=30)).isoformat(" ")
        self.poll(3,1,"rakurs_full_scan",future)
        self.assertEqual(self.latest()["freshness_state"],"invalid_time")
        self.assertFalse(self.observations()["devices"][0]["raw_fresh"])


if __name__=="__main__":
    unittest.main()
