"""Real local SQLite journal with simulated MySQL commit outcomes."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
import pymysql
from standalone import capture_outbox as ob, poll_worker as pw
from standalone.modbus_wire import crc16

def fixture():
    device=dict(id=1,device_key="deye_inverter_1",serial_number="TEST-SERIAL",
                gateway_ip="192.168.89.106",gateway_port=50006,transport="rtu_tcp",slave_id=1)
    response=bytes([1,3,2,0,42])
    response+=crc16(response).to_bytes(2,"little")
    stamp="2026-12-07T15:00:00.123456Z"
    payload=dict(device_key=device["device_key"],poll_uid="v100c_"+"a"*32+"_01",
                 observed_at_utc=stamp,quality="good",transport="gateway",wire_format="rtu",
                 slave_id=1,ingest_source="rakurs_full_scan",
                 frames=[dict(sequence_no=1,captured_at_utc=stamp,function_code=3,
                    start_address=500,requested_count=1,status="ok",words=[42],bits=[],
                    request_hex=pw.make_read("rtu_tcp",1,3,500,1).hex(),
                    response_hex=response.hex(),exception_code=None,error_code=None)],fields=[],signals=[])
    return device,payload

class OutboxTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)
        self.j=ob.Journal(self.path)
        self.addCleanup(lambda:self.j.close())
        self.device,self.payload=fixture()
        self.db=Mock()

    def reopen(self):
        self.j.close()
        self.j=ob.Journal(self.path)

    def test_normal_stage_precedes_mysql_and_clear(self):
        def persist(db,payload):
            self.assertEqual(self.j.pending()["payload"],payload)
            return {"status":"saved","poll_id":7}
        self.assertEqual(self.j.archive(self.db,self.payload,self.device,persist)["poll_id"],7)
        self.assertIsNone(self.j.pending())

    def test_transport_failure_survives_restart_exact_uid(self):
        failing=Mock(side_effect=pymysql.err.OperationalError(2013,"lost"))
        with self.assertRaises(pymysql.err.OperationalError):
            self.j.archive(self.db,self.payload,self.device,failing)
        self.reopen()
        self.assertEqual(self.j.pending()["payload"],self.payload)
        persist=Mock(return_value={"status":"already_saved","poll_id":7})
        self.j.replay(self.db,lambda db:[self.device],persist)
        persist.assert_called_once_with(self.db,self.payload)
        self.assertIsNone(self.j.pending())

    def test_pending_prevents_overwrite_and_identity_change(self):
        self.j.stage(self.payload,self.device)
        with self.assertRaises(ob.OutboxBlocked):
            self.j.stage(dict(self.payload,poll_uid="different_uid"),self.device)
        for changed in ([],[dict(self.device,serial_number="NEW")],[dict(self.device,gateway_port=50007)]):
            persist=Mock()
            with self.assertRaises(ob.OutboxBlocked):
                self.j.replay(self.db,lambda db:changed,persist)
            persist.assert_not_called()
            self.assertEqual(self.j.pending()["payload"],self.payload)

    def test_unknown_receipt_and_invalid_data_fail_closed(self):
        bad=Mock(return_value={"status":"unknown"})
        with self.assertRaises(ob.OutboxBlocked):
            self.j.archive(self.db,self.payload,self.device,bad)
        self.assertIsNotNone(self.j.pending())
        self.j.db.execute("UPDATE pending SET sha256='corrupt'")
        with self.assertRaises(ob.OutboxBlocked):
            self.j.pending()

    def test_atomic_events_and_duplicate_receipt(self):
        with patch.object(ob,"persist_changes") as events:
            persist=Mock(return_value={"status":"saved","poll_id":7})
            self.j.archive(self.db,self.payload,self.device,persist,events=True)
            persist.assert_called_once_with(self.db,self.payload,manage_transaction=False)
            events.assert_called_once()
            self.db.commit.assert_called_once()
            self.j.stage(self.payload,self.device,True)
            events.reset_mock()
            persist=Mock(return_value={"status":"already_saved","poll_id":7})
            self.j.replay(self.db,lambda db:[self.device],persist)
            events.assert_not_called()
            self.db.rollback.assert_called_once()
            self.assertIsNone(self.j.pending())

    def test_ambiguous_commit_retains_event_payload(self):
        self.db.commit.side_effect=pymysql.err.OperationalError(2013,"lost")
        persist=Mock(return_value={"status":"saved","poll_id":7})
        with patch.object(ob,"persist_changes"):
            with self.assertRaises(pymysql.err.OperationalError):
                self.j.archive(self.db,self.payload,self.device,persist,events=True)
        self.reopen()
        self.assertTrue(self.j.pending()["events"])

    def test_lock_and_directory_permissions(self):
        with self.assertRaises(ob.OutboxBlocked):
            ob.Journal(self.path)
        self.j.close()
        self.path.chmod(0o755)
        try:
            with self.assertRaises(ob.OutboxBlocked):
                ob.Journal(self.path)
        finally:
            self.path.chmod(0o700)

    def test_invalid_crc_not_staged(self):
        bad=dict(self.payload,frames=[dict(self.payload["frames"][0],response_hex="010302002a0000")])
        persist=Mock()
        with self.assertRaises(ob.OutboxBlocked):
            self.j.archive(self.db,bad,self.device,persist)
        persist.assert_not_called()
        self.assertIsNone(self.j.pending())

    def test_reconnect_replays_before_new_reads(self):
        self.j.stage(self.payload,self.device)
        with patch.object(ob,"active",self.j),patch.object(pw,"connect",return_value=self.db), \
             patch.object(pw,"ready_devices",return_value=[self.device]), \
             patch.object(pw,"persist",return_value={"status":"saved","poll_id":7}) as persist, \
             patch.object(pw,"run_connected",side_effect=lambda *a:self.assertIsNone(self.j.pending())), \
             patch.object(pw.persistent_rtu,"reset"):
            pw.run_with_reconnect(None)
            persist.assert_called_once_with(self.db,self.payload)

    def test_disabled_session_does_not_open_journal(self):
        with patch.dict(os.environ,{"RAKURS_CAPTURE_OUTBOX_APPROVED":"NO"}),patch.object(ob,"Journal") as j:
            with ob.session():
                self.assertIsNone(ob.active)
            j.assert_not_called()

if __name__=="__main__":
    unittest.main(verbosity=2)
