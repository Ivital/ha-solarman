"""Exercise actual API SELECT predicates without MySQL credentials or Modbus.

SQLite adapter translates MySQL optimizer hints, parameter syntax, null-safe
equality and the few MySQL date/JSON functions used by the queries. Production MySQL execution is covered by the read-only preflight.
"""
import ast
import json
import re
import sqlite3
import sys
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from rakurs_sqlite_json import install_identity_variants

APP = Path(__file__).resolve().parents[1] / "deploy/rakurs/standalone/app.py"
sys.path.insert(0, str(APP.parents[1]))
FUNCTIONS = {"physical_field_reports", "parallel_latest_batch", "latest_modbus_fields", "physical_metadata_reports", "current_selected_signal_rows", "archive_signal_evidence"}


class CurrentEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.create_function("UTC_TIMESTAMP",1,lambda precision:"2026-12-07T00:00:00")
        def timestampdiff(unit,a,b):
            if a is None or b is None:
                return None
            delta=datetime.fromisoformat(b)-datetime.fromisoformat(a)
            micros=(delta.days*86400+delta.seconds)*1000000+delta.microseconds
            if unit=="MICROSECOND":
                return micros
            if unit=="SECOND":
                return (1 if micros>=0 else -1)*(abs(micros)//1000000)
            raise ValueError("Unsupported TIMESTAMPDIFF unit")
        self.db.create_function("TIMESTAMPDIFF",3,timestampdiff)
        self.db.create_function("JSON_EXTRACT",2,lambda raw,path:
            (json.loads(raw).get("word_offsets") or [None])[-1] if raw else None)
        self.db.create_function("JSON_UNQUOTE",1,lambda value:value)
        self.db.executescript("""
        CREATE TABLE rakurs_devices(id INTEGER, device_key TEXT, serial_number TEXT, kind TEXT);
        CREATE TABLE rakurs_parallel_members(device_id INTEGER, member_kind TEXT, member_verified INTEGER, transport_verified INTEGER, modbus_address INTEGER);
        CREATE TABLE rakurs_modbus_fields(id INTEGER, field_key TEXT, group_name TEXT, field_name TEXT, platform TEXT, unit TEXT, registers_json TEXT, derived INTEGER, verified INTEGER);
        CREATE TABLE rakurs_decoder_bindings(device_id INTEGER, field_id INTEGER, signal_id INTEGER, enabled INTEGER, serial_number TEXT, mapping_revision TEXT);
        CREATE TABLE rakurs_modbus_field_samples(device_id INTEGER, field_id INTEGER, observed_at_utc TEXT, value_decimal NUMERIC, value_text TEXT, quality TEXT, ingest_source TEXT);
        CREATE TABLE rakurs_decoded_evidence(device_id INTEGER, field_id INTEGER, signal_id INTEGER, observed_at_utc TEXT, mapping_revision TEXT);
        CREATE TABLE rakurs_signals(id INTEGER, signal_key TEXT, label_uk TEXT, unit TEXT);
        CREATE TABLE rakurs_samples(device_id INTEGER, signal_id INTEGER, observed_at_utc TEXT, value_decimal NUMERIC, quality TEXT, ingest_source TEXT);
        INSERT INTO rakurs_devices VALUES(1,'deye_inverter_1','SERIAL1','inverter');
        INSERT INTO rakurs_parallel_members VALUES(1,'physical',1,1,1);
        INSERT INTO rakurs_modbus_fields VALUES(1,'p3_0211','Load','Load','sensor','W','[653,659]',0,1);
        INSERT INTO rakurs_signals VALUES(7,'load_power','Load','кВт');
        INSERT INTO rakurs_decoder_bindings VALUES(1,1,7,1,'SERIAL1','current');
        INSERT INTO rakurs_modbus_field_samples VALUES(1,1,'2026-12-06T10:00:00',1234,NULL,'good','rakurs_verified_decoder');
        INSERT INTO rakurs_samples VALUES(1,7,'2026-12-06T10:00:00',1.234,'good','rakurs_verified_decoder');
        INSERT INTO rakurs_decoded_evidence VALUES(1,1,7,'2026-12-06T10:00:00','current');
        ALTER TABLE rakurs_samples ADD COLUMN raw_value TEXT;
        ALTER TABLE rakurs_decoded_evidence ADD COLUMN frame_id INTEGER;
        ALTER TABLE rakurs_decoded_evidence ADD COLUMN poll_id INTEGER;
        UPDATE rakurs_decoded_evidence SET frame_id=9,poll_id=11;
        CREATE TABLE rakurs_modbus_frames(id INTEGER,poll_id INTEGER,device_id INTEGER,captured_at_utc TEXT,status TEXT,function_code INTEGER);
        CREATE TABLE rakurs_modbus_poll_runs(id INTEGER,device_id INTEGER,quality TEXT,ingest_source TEXT);
        CREATE TABLE rakurs_modbus_poll_fingerprints(poll_id INTEGER);
        INSERT INTO rakurs_modbus_frames VALUES(9,11,1,'2026-12-06T10:00:00','ok',3);
        INSERT INTO rakurs_modbus_poll_runs VALUES(11,1,'good','rakurs_full_scan');
        INSERT INTO rakurs_modbus_poll_fingerprints VALUES(11);
        ALTER TABLE rakurs_decoder_bindings ADD COLUMN function_code INTEGER;
        ALTER TABLE rakurs_decoder_bindings ADD COLUMN start_address INTEGER;
        ALTER TABLE rakurs_decoder_bindings ADD COLUMN word_count INTEGER;
        ALTER TABLE rakurs_decoder_bindings ADD COLUMN rule_json TEXT;
        UPDATE rakurs_decoder_bindings SET function_code=3,start_address=653,word_count=1,rule_json='{}';
        ALTER TABLE rakurs_modbus_frames ADD COLUMN start_address INTEGER;
        ALTER TABLE rakurs_modbus_frames ADD COLUMN requested_count INTEGER;
        UPDATE rakurs_modbus_frames SET start_address=650,requested_count=4;
        ALTER TABLE rakurs_modbus_poll_runs ADD COLUMN slave_id INTEGER;
        ALTER TABLE rakurs_modbus_poll_runs ADD COLUMN transport TEXT;
        ALTER TABLE rakurs_modbus_poll_runs ADD COLUMN status TEXT;
        ALTER TABLE rakurs_modbus_poll_runs ADD COLUMN request_count INTEGER;
        ALTER TABLE rakurs_modbus_poll_runs ADD COLUMN response_count INTEGER;
        ALTER TABLE rakurs_modbus_poll_runs ADD COLUMN exception_count INTEGER;
        UPDATE rakurs_modbus_poll_runs SET slave_id=1,transport='gateway',status='complete',
            request_count=1,response_count=1,exception_count=0;
        """)
        install_identity_variants(self.db)
        def rows(sql, params=()):
            # SQLite executes the same predicates; only the known MySQL
            # optimizer directives are translated. Unknown hints still fail.
            for index in ("PRIMARY", "uq_decoder_signal", "ix_decoder_evidence_signal"):
                sql = sql.replace(" FORCE INDEX (" + index + ")", "")
            sql = sql.replace("STRAIGHT_JOIN", "JOIN").replace("%s", "?").replace(" <=> ", " IS ")
            for unit in ("SECOND","MICROSECOND"):
                sql=sql.replace("TIMESTAMPDIFF("+unit+",","TIMESTAMPDIFF('"+unit+"',")
            return [dict(r) for r in self.db.execute(sql, params)]
        source = ast.parse(APP.read_text(encoding="utf-8"))
        nodes = [n for n in source.body if isinstance(n, ast.FunctionDef) and n.name in FUNCTIONS]
        self.assertEqual(len(nodes), len(FUNCTIONS))
        self.rows = rows
        self.ns = {"__package__":"standalone", "rows": rows, "Decimal": Decimal,
                   "LIVE_FIELD_REPORTS": {"p3_0211":("load_power","Load","W","кВт")},
                   "PARALLEL_SIGNAL_KEYS":("load_power",), "json":json, "re":re,
                   "METADATA_REPORTS":{"p3_0119":("bms_current","bms_current_report"),"p3_0180":("grid_power_factor","percent")}}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),str(APP),"exec"),self.ns)
        self.devices=[{"id":1,"kind":"inverter","member_verified":1,"transport_verified":1}]

    def projected(self):
        return self.ns["physical_field_reports"](self.devices)

    def batch(self):
        return self.ns["parallel_latest_batch"](self.devices)

    def verified(self):
        return self.ns["latest_modbus_fields"](1)[0]["physical_verified"]

    def assert_rejected(self):
        self.assertEqual(self.projected(),[])
        self.assertEqual(self.batch(),[])
        self.assertEqual(self.verified(),0)
        self.assertEqual(self.ns["current_selected_signal_rows"](1,("load_power",)),[])

    def test_current_revision_passes(self):
        self.assertEqual(self.projected()[0]["value_decimal"],Decimal("1.234"))
        self.assertEqual(self.batch()[0]["value_decimal"],Decimal("1.234"))
        self.assertEqual(self.verified(),1)

    def test_approved_variant_preserves_exact_source_checks(self):
        self.db.execute("UPDATE rakurs_decoder_bindings SET identity_variants_json=?",
                        (json.dumps([{"base_revision":"current","mapping_revision":"C062",
                                      "identity":{"18":49250}}]),))
        self.db.execute("UPDATE rakurs_decoded_evidence SET mapping_revision='C062'")
        self.assertEqual(self.projected()[0]["value_decimal"],Decimal("1.234"))
        self.assertEqual(self.batch()[0]["value_decimal"],Decimal("1.234"))
        self.assertEqual(self.verified(),1)
        self.assertEqual(len(self.selected()),1)
        for mutation in (
            "UPDATE rakurs_decoder_bindings SET mapping_revision='changed'",
            "UPDATE rakurs_decoded_evidence SET mapping_revision='unapproved'",
            "UPDATE rakurs_decoded_evidence SET signal_id=8",
            "UPDATE rakurs_decoder_bindings SET enabled=0",
            "DELETE FROM rakurs_modbus_poll_fingerprints",
        ):
            with self.subTest(mutation=mutation):
                self.db.execute("SAVEPOINT variant")
                try:
                    self.db.execute(mutation)
                    self.assert_rejected()
                finally:
                    self.db.execute("ROLLBACK TO variant")
                    self.db.execute("RELEASE variant")
        self.db.execute("UPDATE rakurs_decoded_evidence SET mapping_revision='current'")
        self.assertEqual(self.verified(),1)
        self.assertEqual(len(self.selected()),1)

    def test_current_paths_reject_broken_primary_proof(self):
        for sql in (
            "DELETE FROM rakurs_modbus_poll_fingerprints",
            "UPDATE rakurs_modbus_frames SET status='error'",
            "UPDATE rakurs_modbus_frames SET device_id=2",
            "UPDATE rakurs_modbus_frames SET captured_at_utc='2026-12-06T10:00:01'",
            "UPDATE rakurs_modbus_frames SET requested_count=2",
            "UPDATE rakurs_modbus_poll_runs SET slave_id=2",
            "UPDATE rakurs_modbus_poll_runs SET status='partial'",
            "UPDATE rakurs_modbus_poll_runs SET response_count=0",
            "UPDATE rakurs_modbus_poll_runs SET exception_count=1",
        ):
            with self.subTest(sql=sql):
                self.db.execute("SAVEPOINT rejected")
                try:
                    self.db.execute(sql)
                    self.assert_rejected()
                finally:
                    self.db.execute("ROLLBACK TO rejected")
                    self.db.execute("RELEASE rejected")

    def test_stale_revision_rejected(self):
        self.db.execute("UPDATE rakurs_decoded_evidence SET mapping_revision='old'")
        self.assert_rejected()

    def test_no_evidence_rejected(self):
        self.db.execute("DELETE FROM rakurs_decoded_evidence")
        self.assert_rejected()

    def test_disabled_binding_rejected(self):
        self.db.execute("UPDATE rakurs_decoder_bindings SET enabled=0")
        self.assert_rejected()

    def test_wrong_serial_rejected(self):
        self.db.execute("UPDATE rakurs_decoder_bindings SET serial_number='OTHER'")
        self.assert_rejected()

    def test_wrong_signal_rejected(self):
        self.db.execute("UPDATE rakurs_decoded_evidence SET signal_id=8")
        self.assert_rejected()

    def test_unverified_membership_rejected(self):
        self.db.execute("UPDATE rakurs_parallel_members SET transport_verified=0")
        self.assert_rejected()

    def test_latest_stale_does_not_relabel_earlier_record(self):
        self.db.execute("INSERT INTO rakurs_modbus_field_samples VALUES(1,1,'2026-12-06T11:00:00',2222,NULL,'good','rakurs_verified_decoder')")
        self.db.execute("INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,value_decimal,quality,ingest_source) VALUES(1,7,'2026-12-06T11:00:00',2.222,'good','rakurs_verified_decoder')")
        self.assert_rejected()

    def test_legacy_archive_remains_available_not_promoted(self):
        self.db.execute("DELETE FROM rakurs_decoded_evidence")
        self.db.execute("UPDATE rakurs_samples SET ingest_source='legacy_import'")
        self.assertEqual(self.projected(),[])
        self.assertEqual(self.batch()[0]["ingest_source"],"legacy_import")
        self.assertEqual(self.verified(),0)

    def test_field_only_binding_uses_null_safe_signal_match(self):
        self.db.execute("UPDATE rakurs_decoder_bindings SET signal_id=NULL")
        self.db.execute("UPDATE rakurs_decoded_evidence SET signal_id=NULL")
        self.assertEqual(len(self.projected()),1)
        self.assertEqual(self.verified(),1)
        self.db.execute("UPDATE rakurs_decoded_evidence SET signal_id=7")
        self.assert_rejected()

    def test_metadata_bms_requires_null_signal_evidence(self):
        self.db.execute("UPDATE rakurs_modbus_fields SET field_key='p3_0119',unit='A'")
        self.db.execute("UPDATE rakurs_modbus_field_samples SET value_decimal=49")
        self.db.execute("UPDATE rakurs_decoder_bindings SET signal_id=NULL")
        self.db.execute("UPDATE rakurs_decoded_evidence SET signal_id=NULL")
        load=self.ns["physical_metadata_reports"]
        self.assertEqual(load(1,("bms_current",))["bms_current"]["value_decimal"],Decimal(49))
        self.db.execute("UPDATE rakurs_modbus_poll_runs SET slave_id=2")
        self.assertEqual(load(1,("bms_current",)),{})
        self.db.execute("UPDATE rakurs_modbus_poll_runs SET slave_id=1")
        self.db.execute("UPDATE rakurs_decoded_evidence SET signal_id=7")
        self.assertEqual(load(1,("bms_current",)),{})
        self.db.execute("UPDATE rakurs_decoded_evidence SET signal_id=NULL,mapping_revision='old'")
        self.assertEqual(load(1,("bms_current",)),{})

    def test_metadata_pf_exact_latest_signed_and_microsecond_boundary(self):
        self.db.execute("UPDATE rakurs_modbus_fields SET field_key='p3_0180',unit='%'")
        self.db.execute("UPDATE rakurs_modbus_field_samples SET value_decimal=-39.1,observed_at_utc='2026-12-06T23:58:00'")
        self.db.execute("UPDATE rakurs_decoder_bindings SET signal_id=NULL,start_address=621")
        self.db.execute("UPDATE rakurs_decoded_evidence SET signal_id=NULL,observed_at_utc='2026-12-06T23:58:00'")
        self.db.execute("UPDATE rakurs_modbus_frames SET start_address=621,requested_count=1,captured_at_utc='2026-12-06T23:58:00'")
        load=self.ns["physical_metadata_reports"]
        self.assertEqual(load(1,("grid_power_factor",))["grid_power_factor"]["value_decimal"],Decimal("-39.1"))
        for stamp in ("2026-12-06T23:57:59.999999","2026-12-07T00:00:00.000001"):
            self.db.execute("SAVEPOINT pf_time")
            for table,col in (("rakurs_modbus_field_samples","observed_at_utc"),("rakurs_decoded_evidence","observed_at_utc"),("rakurs_modbus_frames","captured_at_utc")):
                self.db.execute(f"UPDATE {table} SET {col}=?",(stamp,))
            self.assertEqual(load(1,("grid_power_factor",)),{})
            self.db.execute("ROLLBACK TO pf_time")
            self.db.execute("RELEASE pf_time")
        self.db.execute("INSERT INTO rakurs_modbus_field_samples VALUES(1,1,'2026-12-06T23:59:59',NULL,NULL,'out_of_range','rakurs_verified_decoder')")
        self.assertEqual(load(1,("grid_power_factor",)),{})

    def test_legacy_null_source_does_not_gain_verified_provenance(self):
        self.db.execute("DELETE FROM rakurs_decoded_evidence")
        self.db.execute("UPDATE rakurs_samples SET ingest_source=NULL")
        self.assertEqual(self.projected(),[])
        self.assertIsNone(self.batch()[0]["ingest_source"])

    def selected(self,keys=None):
        return self.ns["current_selected_signal_rows"](1,keys)

    def test_alarm_uses_current_evidence_and_never_falls_back(self):
        from standalone.alert_monitor import condition_for, parse_time, rule_readings
        rule = dict(slot=1, signal="load_power", unit="кВт", direction="below",
                    threshold="2", hysteresis="0.2", gap=180)
        now = parse_time("2026-12-06T10:00:05")
        def check():
            readings = rule_readings(self.ns["current_selected_signal_rows"],
                                     {1: {"id": 1}}, {1}, {"low": rule})
            return condition_for(rule, readings.get((1, "load_power")), now)[0]
        self.assertIs(check(), True)
        for mutation in (
            "UPDATE rakurs_samples SET quality='bad'",
            "UPDATE rakurs_samples SET value_decimal=0",
            "UPDATE rakurs_modbus_field_samples SET value_decimal=0",
            "UPDATE rakurs_modbus_fields SET unit='A'",
            "UPDATE rakurs_signals SET unit='W'",
            "UPDATE rakurs_samples SET ingest_source='legacy_import'",
            "UPDATE rakurs_samples SET value_decimal=NULL",
            "UPDATE rakurs_decoder_bindings SET mapping_revision='replaced'",
            "UPDATE rakurs_parallel_members SET transport_verified=0",
            "DELETE FROM rakurs_modbus_poll_fingerprints",
            "UPDATE rakurs_modbus_frames SET requested_count=3",
            "INSERT INTO rakurs_samples VALUES(1,7,'2026-12-06T10:00:04',0,'good','rakurs_verified_decoder',NULL)",
        ):
            with self.subTest(mutation=mutation):
                self.db.execute("SAVEPOINT sample")
                self.db.execute(mutation)
                self.assertIsNone(check())
                self.db.execute("ROLLBACK TO sample")
                self.db.execute("RELEASE sample")

    def test_threshold_episode_uses_enabled_slot_and_verified_readings(self):
        from contextlib import nullcontext
        from datetime import timedelta
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        import standalone
        from standalone import alert_monitor as alarms

        now = alarms.parse_time("2026-12-06T10:00:05")
        rules = alarms.rules_from_config({"rules": [
            dict(id=key, slot=slot, signal="battery_soc", unit="%", direction="below",
                 threshold=20, hysteresis=3, delay_seconds=0, max_gap_seconds=180)
            for key, slot in (("soc", 1), ("same", 1), ("secondary", 2))]})
        devices = [dict(id=11, slot_no=1, member_verified=True, transport_verified=True, modbus_address=1),
                   dict(id=12, slot_no=2, member_verified=True, transport_verified=False)]
        state = alarms.empty_state()
        select = Mock()
        def one(sql, params=()):
            if "rakurs_device_settings" in sql:
                return dict(enabled=True, verified_connection=True)
            if "rakurs_modbus_poll_runs" in sql:
                return dict(quality="good", status="complete", response_count=1,
                            exception_count=0, observed_at_utc=now)
            self.assertEqual(sql, "SELECT 1 AS n")
        web = SimpleNamespace(app=SimpleNamespace(app_context=nullcontext), one=one, rows=lambda *args: [],
                              open_db=None, parallel_registered_devices=lambda: devices,
                              collector_health=lambda: dict(enabled=True, worker_online=True, collector_active=True,
                                                            interval_seconds=15),
                              current_selected_signal_rows=select)
        telemetry = SimpleNamespace(load=lambda *args: {}, group_conditions=lambda data: [])
        def step(expected, **changes):
            nonlocal now
            now += timedelta(seconds=15)
            reading = dict(signal_key="battery_soc", unit="%", quality="good", value_decimal=19,
                           observed_at_utc=now, ingest_source="rakurs_verified_decoder", register_verified=True)
            reading.update(changes)
            select.reset_mock()
            select.return_value = [reading]
            alarms.run_once()
            select.assert_called_once_with(11, ("battery_soc",))
            self.assertEqual(state["rules"]["signal_soc"]["phase"], expected)
            self.assertEqual(state["rules"]["signal_secondary"]["phase"], "unknown")
        with patch.multiple(standalone, app=web, telemetry_quality=telemetry, create=True), \
             patch.multiple(alarms, read_state=lambda: state, write_state=lambda s: None,
                            load_rules=lambda: rules, utc_now=lambda: now):
            step("unknown", quality="bad")
            step("unknown", ingest_source="legacy_import")
            step("unknown", register_verified=False)
            step("unknown", observed_at_utc=now + timedelta(seconds=16))
            step("unknown", observed_at_utc=now - timedelta(minutes=5))
            step("active", value_decimal=0)
            step("unknown", value_decimal=25, quality="bad")
            step("active")
            step("active", value_decimal=22)
            step("normal", value_decimal=25)
            now += timedelta(seconds=15)
            web.rows = Mock(side_effect=TimeoutError)
            with patch.object(alarms, "write_state") as write:
                preview = alarms.run_once(persist=False)
                write.assert_not_called()
                self.assertEqual(preview["pipeline"]["failed_probes"], ["channel_1"])
                self.assertEqual(preview["rules"]["mysql"]["phase"], "normal")
                self.assertEqual(preview["rules"]["diagnostics"]["phase"], "active")
                self.assertEqual(preview["rules"]["slot_1"]["phase"], "unknown")
        self.assertEqual([e["kind"] for e in state["events"] if e["key"] == "signal_soc"],
                         ["active", "unknown", "active", "recovered"])

    def test_poll_window_and_mature_decode_use_exact_physical_sample(self):
        from standalone import alert_monitor as monitor
        from types import SimpleNamespace
        from unittest.mock import patch

        self.db.executescript("""
            ALTER TABLE rakurs_modbus_poll_runs ADD observed_at_utc TEXT;
            ALTER TABLE rakurs_modbus_poll_fingerprints ADD created_at_utc TEXT;
            ALTER TABLE rakurs_modbus_field_samples ADD received_at_utc TEXT;
            ALTER TABLE rakurs_samples ADD received_at_utc TEXT;
            ALTER TABLE rakurs_decoder_bindings ADD approved_at_utc TEXT;
            UPDATE rakurs_modbus_poll_runs SET observed_at_utc='2026-12-06T10:00:00';
            UPDATE rakurs_modbus_poll_fingerprints SET created_at_utc='2026-12-06T10:00:01';
            UPDATE rakurs_modbus_field_samples SET received_at_utc='2026-12-06T10:00:02',value_decimal=0;
            UPDATE rakurs_samples SET received_at_utc='2026-12-06T10:00:03',value_decimal=0;
            UPDATE rakurs_signals SET signal_key='pv_power';
            UPDATE rakurs_modbus_fields SET field_key='p3_0220';
            UPDATE rakurs_decoder_bindings SET approved_at_utc='2026-12-01',start_address=672,word_count=4;
            UPDATE rakurs_modbus_frames SET start_address=584,requested_count=125;
            INSERT INTO rakurs_modbus_poll_runs VALUES
              (1,1,'bad','rakurs_poll_worker',1,'gateway','exception',1,0,1,'2026-12-06T09:58:00'),
              (2,1,'good','rakurs_full_scan',1,'gateway','complete',1,1,0,'2026-12-06T09:58:15'),
              (3,1,'good','rakurs_poll_worker',1,'gateway','complete',2,1,0,'2026-12-06T09:58:30'),
              (4,1,'bad','legacy_import',1,'gateway','exception',1,0,1,'2026-12-06T10:00:20'),
              (5,1,'bad','rakurs_full_scan',2,'gateway','exception',1,0,1,'2026-12-06T10:00:30');
        """)
        now = monitor.parse_time("2026-12-06T10:01:00Z")
        device = dict(id=1, modbus_address=1, serial_number="SERIAL1")
        def rows(sql, args):
            return self.rows(sql, tuple(x.isoformat() if isinstance(x, datetime) else x for x in args))
        def one(sql, args):
            return next(iter(rows(sql, args)), None)
        def report():
            with patch.object(monitor, "utc_now", return_value=now):
                return monitor.channel_status(SimpleNamespace(rows=rows, one=one), device, 15, now)
        r = report()
        self.assertEqual((r["state"],r["polls"],r["failed_polls"],r["failure_runs"]), ("fresh",4,2,2))
        self.assertEqual((r["requests"],r["responses"],r["missing_fingerprints"]), (5,3,1))
        self.assertEqual(r["decoder"]["decode_seconds"], 2)
        for mutation, expected in (
            ("UPDATE rakurs_samples SET received_at_utc='2026-12-06T10:00:32'", "delayed"),
            ("UPDATE rakurs_samples SET received_at_utc='2026-12-06T10:00:31'", "on_time"),
            ("UPDATE rakurs_samples SET received_at_utc='2026-12-06T09:59:59'", "clock_mismatch"),
            ("UPDATE rakurs_modbus_frames SET requested_count=91", "no_eligible_frame"),
            ("UPDATE rakurs_modbus_poll_fingerprints SET created_at_utc='2026-12-06T10:00:31'", "no_eligible_frame"),
            ("UPDATE rakurs_decoded_evidence SET mapping_revision='old'", "evidence_missing"),
            ("UPDATE rakurs_decoded_evidence SET frame_id=7", "evidence_missing"),
            ("UPDATE rakurs_modbus_field_samples SET quality='bad'", "evidence_missing"),
            ("UPDATE rakurs_samples SET ingest_source='legacy_import'", "evidence_missing"),
            ("DELETE FROM rakurs_modbus_poll_fingerprints", "unknown"),
        ):
            with self.subTest(mutation=mutation):
                self.db.execute("SAVEPOINT data")
                self.db.execute(mutation)
                self.assertEqual(report()["decoder"]["state"], expected)
                self.db.execute("ROLLBACK TO data")
                self.db.execute("RELEASE data")
        # An approved identity variant is verified evidence for the monitor too;
        # an unapproved revision, or a variant list that is absent, is not.
        variant = json.dumps([{"base_revision":"current","mapping_revision":"C062","identity":{"18":49250}}])
        self.db.execute("SAVEPOINT variant")
        self.db.execute("UPDATE rakurs_decoder_bindings SET identity_variants_json=?", (variant,))
        self.db.execute("UPDATE rakurs_decoded_evidence SET mapping_revision='C062'")
        self.assertEqual(report()["decoder"]["state"], "on_time")
        self.db.execute("UPDATE rakurs_decoded_evidence SET mapping_revision='C063'")
        self.assertEqual(report()["decoder"]["state"], "evidence_missing")
        self.db.execute("UPDATE rakurs_decoder_bindings SET identity_variants_json=NULL")
        self.db.execute("UPDATE rakurs_decoded_evidence SET mapping_revision='C062'")
        self.assertEqual(report()["decoder"]["state"], "evidence_missing")
        self.db.execute("ROLLBACK TO variant")
        self.db.execute("RELEASE variant")
        self.db.executescript("""
            INSERT INTO rakurs_modbus_poll_runs VALUES
              (12,1,'good','rakurs_full_scan',1,'gateway','complete',1,1,0,'2026-12-06T10:00:10');
            INSERT INTO rakurs_modbus_poll_fingerprints VALUES(12,'2026-12-06T10:00:11');
            INSERT INTO rakurs_modbus_frames VALUES(10,12,1,'2026-12-06T10:00:10','ok',3,584,125);
        """)
        self.assertEqual(report()["decoder"]["state"], "evidence_missing")
        self.db.execute("UPDATE rakurs_modbus_poll_runs SET status='failed' WHERE id=12")
        r = report()
        self.assertEqual(r["state"], "failed")
        self.assertEqual([item[2] for item in monitor.channel_rules(1,r)], [True,True,True,None,None])
        with patch.object(monitor, "POLL_CAP", 1):
            self.assertEqual(report()["state"], "overflow")

    def archive(self):
        sql=self.ns["archive_signal_evidence"](
            "SELECT * FROM rakurs_samples WHERE device_id=1")
        return self.rows(sql)[0]

    def test_selected_current_single_multi_and_all(self):
        self.assertEqual(len(self.selected()),1)
        self.assertEqual(self.selected(("load_power",)),self.selected())
        self.assertEqual(self.selected(("load_power","missing")),self.selected())
        self.assertEqual(self.selected(()),[])
        self.assertEqual(self.selected(("missing",)),[])

    def test_selected_register_verified_boolean_and_measured_zero(self):
        self.assertIs(self.selected()[0]["register_verified"], True)
        self.db.execute("UPDATE rakurs_samples SET value_decimal=0")
        self.assertEqual(self.selected(),[])
        self.db.execute("UPDATE rakurs_modbus_field_samples SET value_decimal=0")
        record=self.selected()[0]
        self.assertEqual(record["value_decimal"],0)
        self.assertIs(record["register_verified"],True)
        self.db.execute("UPDATE rakurs_samples SET quality='bad'")
        self.assertIs(self.selected()[0]["register_verified"],False)
        self.db.execute("UPDATE rakurs_samples SET quality='good',value_decimal=NULL")
        self.assertIs(self.selected()[0]["register_verified"],False)
        self.db.execute("UPDATE rakurs_samples SET value_decimal=1,ingest_source='legacy_import'")
        self.db.execute("DELETE FROM rakurs_decoded_evidence")
        self.assertIs(self.selected()[0]["register_verified"],False)
        self.db.execute("UPDATE rakurs_samples SET ingest_source=NULL")
        self.assertIs(self.selected()[0]["register_verified"],False)
        self.db.execute("UPDATE rakurs_samples SET ingest_source='rakurs_verified_decoder'")
        self.assertEqual(self.selected(),[])

    def test_selected_missing_provenance_fields_fail_closed(self):
        records = [
            {"value_decimal": 0, "quality": "good"},
            {"value_decimal": 1, "ingest_source": "rakurs_verified_decoder"},
            {"quality": "good", "ingest_source": "rakurs_verified_decoder"},
            {"value_decimal": -1, "quality": "good", "ingest_source": "legacy_import"},
            {"value_decimal": -1, "quality": "good", "ingest_source": "rakurs_verified_decoder"},
        ]
        self.ns["rows"] = lambda sql, args: records
        result = self.selected()
        self.assertEqual([r["register_verified"] for r in result],
                         [False, False, False, False, True])
        self.assertEqual(result[0]["value_decimal"], 0)
        self.assertEqual(result[-1]["value_decimal"], -1)

    def test_selected_primary_index_contract(self):
        captured=[]
        def capture(sql,args):
            captured.append((sql,args))
            return self.rows(sql,args)
        self.ns["rows"]=capture
        for keys in (None,("load_power",)):
            self.assertEqual(len(self.selected(keys)),1)
        self.assertEqual(len(captured),3)
        self.assertIn("rakurs_samples m FORCE INDEX (PRIMARY)",captured[0][0])
        self.assertEqual(captured[0][1],(1,1))
        self.assertIn("SELECT id,signal_key FROM rakurs_signals",captured[1][0])
        sql,args=captured[2]
        self.assertIn("FORCE INDEX (PRIMARY) WHERE mx.device_id=%s AND mx.signal_id=%s",sql)
        self.assertIn("ORDER BY mx.observed_at_utc DESC LIMIT 1",sql)
        self.assertIn("e.mapping_revision=b.mapping_revision",sql)
        self.assertEqual(args,(1,7,"load_power"))

    def test_selected_legacy_preserved(self):
        self.db.execute("UPDATE rakurs_samples SET ingest_source='legacy_import'")
        self.db.execute("DELETE FROM rakurs_decoded_evidence")
        self.assertEqual(self.selected()[0]["ingest_source"],"legacy_import")

    def test_v116_mysql_optimizer_contract(self):
        captured=[]
        def capture(sql,args):
            captured.append((sql,args))
            return self.rows(sql,args)
        self.ns["rows"]=capture
        self.assertEqual(self.batch()[0]["value_decimal"],Decimal("1.234"))
        self.assertEqual(len(captured),4)
        signal_catalog,signals,catalog,fields=(q for q,_ in captured)
        self.assertIn("SELECT id,signal_key FROM rakurs_signals",signal_catalog)
        self.assertIn("rakurs_samples AS mx FORCE INDEX (PRIMARY)",signals)
        self.assertIn("rakurs_decoder_bindings b FORCE INDEX (uq_decoder_signal)",signals)
        self.assertIn("WHERE mx.device_id=%s AND mx.signal_id=%s",signals)
        self.assertEqual(captured[1][1],(1,7))
        self.assertIn("ORDER BY mx.observed_at_utc DESC LIMIT 1) AS latest_signal",signals)
        self.assertIn("b.enabled=1",catalog)
        self.assertIn("b.device_id IN",catalog)
        self.assertIn("rakurs_modbus_field_samples x FORCE INDEX (PRIMARY)",fields)
        self.assertIn("WHERE x.device_id=%s AND x.field_id=%s",fields)
        self.assertEqual(captured[3][1],(1,1))
        self.assertIn("ORDER BY x.observed_at_utc DESC LIMIT 1) AS latest_field",fields)
        self.assertIn("STRAIGHT_JOIN rakurs_decoded_evidence e",fields)
        self.assertIn("e.mapping_revision=b.mapping_revision",fields)
        sql=self.ns["archive_signal_evidence"]("SELECT * FROM rakurs_samples")
        self.assertIn("rakurs_decoded_evidence e FORCE INDEX (ix_decoder_evidence_signal)",sql)
        self.assertIn("STRAIGHT_JOIN rakurs_modbus_frames f",sql)

    def test_v117_latest_union_preserves_null_and_physical_source_precedence(self):
        self.db.execute("INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,value_decimal,quality,ingest_source) VALUES(1,7,'2026-12-06T11:00:00',NULL,'unknown','legacy_import')")
        self.db.execute("INSERT INTO rakurs_modbus_field_samples VALUES(1,1,'2026-12-06T11:00:00',9999,NULL,'bad','rakurs_verified_decoder')")
        self.assertEqual(self.projected()[0]["value_decimal"],Decimal("1.234"))
        self.assertEqual(self.batch()[0]["value_decimal"],Decimal("1.234"))
        self.db.execute("DELETE FROM rakurs_decoder_bindings")
        self.assertIsNone(self.batch()[0]["value_decimal"])
        self.assertEqual(self.batch()[0]["observed_at_utc"],"2026-12-06T11:00:00")

    def test_v117_missing_stream_and_second_device_are_independent(self):
        self.db.execute("INSERT INTO rakurs_devices VALUES(2,'deye_inverter_2','SERIAL2','inverter')")
        self.db.execute("INSERT INTO rakurs_signals VALUES(8,'pv_power','PV','кВт')")
        self.db.execute("INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,value_decimal,quality,ingest_source) VALUES(2,8,'2026-12-06T11:00:00',2,'good','legacy_import')")
        self.ns["PARALLEL_SIGNAL_KEYS"]=("load_power","pv_power","missing")
        self.devices.append({"id":2,"kind":"inverter","member_verified":1,"transport_verified":1})
        result=self.batch()
        self.assertEqual({(r["device_key"],r["signal_key"]) for r in result},
                         {("deye_inverter_1","load_power"),("deye_inverter_2","pv_power")})

    def test_v121_modbus_exact_latest_primary_index(self):
        captured=[]
        self.ns["rows"]=lambda sql,args: captured.append((sql,args)) or []
        self.ns["latest_modbus_fields"](1)
        sql,args=captured[0]
        self.assertIn("rakurs_modbus_field_samples m FORCE INDEX (PRIMARY)",sql)
        self.assertIn("FROM rakurs_modbus_field_samples FORCE INDEX (PRIMARY)",sql)
        self.assertEqual(args,(1,1))
        self.assertIn("MAX(observed_at_utc) AS latest_at",sql)
        self.assertIn("GROUP BY device_id,field_id",sql)
        self.assertIn("m.observed_at_utc=newest.latest_at",sql)
        self.assertIn("e.mapping_revision=b.mapping_revision",sql)

    def test_v121_modbus_keeps_missing_and_latest_bad_rows(self):
        self.db.execute("INSERT INTO rakurs_modbus_fields VALUES(2,'missing','G','M','sensor','W','[]',0,0)")
        self.db.execute("INSERT INTO rakurs_modbus_field_samples VALUES(1,1,'2026-12-06T11:00:00',NULL,NULL,'bad','legacy_import')")
        self.db.execute("INSERT INTO rakurs_modbus_field_samples VALUES(2,1,'2026-12-06T12:00:00',9999,NULL,'good','legacy_import')")
        current,missing=self.ns["latest_modbus_fields"](1)
        self.assertEqual(current["observed_at_utc"],"2026-12-06T11:00:00")
        self.assertIsNone(current["value_decimal"])
        self.assertEqual(current["quality"],"bad")
        self.assertEqual(current["physical_verified"],0)
        self.assertIsNone(missing["observed_at_utc"])
        self.assertEqual(missing["field_key"],"missing")

    def test_single_field_exact_latest_matches_full_inventory(self):
        self.db.execute("INSERT INTO rakurs_modbus_fields VALUES(2,'missing','G','M','sensor','W','[]',0,0)")
        load=self.ns["latest_modbus_fields"]
        def parity():
            all_rows=load(1)
            for row in all_rows:
                self.assertEqual(load(1,field_key=row["field_key"]),[row])
            self.assertEqual(load(1,field_key="unknown"),[])
        parity()
        self.db.execute("INSERT INTO rakurs_modbus_field_samples VALUES(1,1,'2026-12-06T11:00:00',NULL,NULL,'bad','legacy_import')")
        self.db.execute("INSERT INTO rakurs_modbus_field_samples VALUES(2,1,'2026-12-06T12:00:00',9999,NULL,'good','legacy_import')")
        parity()
        self.assertIsNone(load(1,field_key="p3_0211")[0]["value_decimal"])
        self.assertEqual(load(1,field_key="p3_0211")[0]["quality"],"bad")

    def test_v118_counter_joined_evidence_matches_reference(self):
        source=ast.parse((APP.parent/"counter_estimates.py").read_text(encoding="utf-8"))
        node=next(n for n in source.body if isinstance(n,ast.FunctionDef)
                  and n.name=="joined_counter_rows_sql")
        ns={}
        exec(compile(ast.Module(body=[node],type_ignores=[]),"counter_estimates.py","exec"),ns)
        joined=ns["joined_counter_rows_sql"]()
        args=(1,"2026-12-06T00:00:00","2026-12-07T00:00:00","load_power",10)
        base=("SELECT m.device_id,s.id AS signal_id,s.signal_key,s.unit,m.value_decimal,"
              "m.quality,m.observed_at_utc,m.ingest_source,e.mapping_revision "
              "FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY) "
              "ON m.device_id=%s AND m.signal_id=s.id AND m.observed_at_utc BETWEEN %s AND %s "
              "LEFT JOIN rakurs_decoded_evidence e ON e.device_id=m.device_id "
              "AND e.signal_id=m.signal_id AND e.observed_at_utc=m.observed_at_utc "
              "WHERE s.signal_key=%s LIMIT %s")
        old=self.ns["archive_signal_evidence"](base)+" ORDER BY observed_at_utc"
        def check():
            reference=self.rows(old,args)
            actual=self.rows(joined,args)
            self.assertEqual(actual,[{k:r[k] for k in actual[0]} for r in reference])
        check()
        self.db.execute("UPDATE rakurs_decoder_bindings SET enabled=0,mapping_revision='changed'")
        check()
        self.db.execute("UPDATE rakurs_modbus_frames SET status='error'")
        check()
        self.db.execute("UPDATE rakurs_modbus_frames SET status='ok'")
        self.db.execute("UPDATE rakurs_samples SET quality='bad'")
        check()
        self.db.execute("UPDATE rakurs_samples SET quality='good',value_decimal=NULL")
        check()
        self.db.execute("UPDATE rakurs_samples SET value_decimal=1.234,ingest_source='legacy_import'")
        check()
        self.db.execute("UPDATE rakurs_samples SET ingest_source='rakurs_verified_decoder'")
        self.db.execute("INSERT INTO rakurs_decoded_evidence VALUES(1,2,7,'2026-12-06T10:00:00','other',9,11)")
        actual=self.rows(joined,args)
        self.assertEqual(len(actual),len(self.rows(old,args)))
        self.assertEqual(len(actual),2)
        self.assertEqual(len({r["observed_at_utc"] for r in actual}),1)
        self.assertEqual({r["archive_evidence_state"] for r in actual},{"recorded","missing_or_mismatched"})
        self.db.execute("DELETE FROM rakurs_modbus_poll_fingerprints")
        check()
        self.db.execute("DELETE FROM rakurs_decoded_evidence")
        check()

    def test_archive_evidence_survives_revision_change(self):
        self.db.execute("UPDATE rakurs_decoder_bindings SET mapping_revision='new',enabled=0")
        self.assertEqual(self.selected(),[])
        self.assertEqual(self.archive()["archive_evidence_state"],"recorded")
        self.assertEqual(self.archive()["value_decimal"],1.234)

    def test_archive_missing_evidence_preserves_record(self):
        self.db.execute("DELETE FROM rakurs_decoded_evidence")
        self.assertEqual(self.archive()["archive_evidence_state"],"missing_or_mismatched")
        self.assertEqual(self.archive()["value_decimal"],1.234)

    def test_archive_wrong_signal_or_frame(self):
        self.db.execute("UPDATE rakurs_decoded_evidence SET signal_id=8")
        self.assertEqual(self.archive()["archive_evidence_state"],"missing_or_mismatched")
        self.db.execute("UPDATE rakurs_decoded_evidence SET signal_id=7")
        self.db.execute("UPDATE rakurs_modbus_frames SET captured_at_utc='2026-12-06T10:00:01'")
        self.assertEqual(self.archive()["archive_evidence_state"],"missing_or_mismatched")

    def test_archive_missing_fingerprint(self):
        self.db.execute("DELETE FROM rakurs_modbus_poll_fingerprints")
        self.assertEqual(self.archive()["archive_evidence_state"],"missing_or_mismatched")

    def test_archive_legacy_source(self):
        self.db.execute("UPDATE rakurs_samples SET ingest_source='legacy_import'")
        self.assertEqual(self.archive()["archive_evidence_state"],"legacy_or_other")
        self.db.execute("UPDATE rakurs_samples SET ingest_source=NULL")
        self.assertEqual(self.archive()["archive_evidence_state"],"legacy_or_other")


if __name__ == "__main__":
    unittest.main()
