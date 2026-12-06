"""Exercise actual API SELECT predicates without MySQL credentials or Modbus.

SQLite adapter changes only MySQL join hints, parameter syntax and null-safe
equality. Production MySQL execution is covered by the read-only preflight.
"""
import ast
import json
import re
import sqlite3
import unittest
from decimal import Decimal
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "deploy/rakurs/standalone/app.py"
FUNCTIONS = {"physical_field_reports", "parallel_latest_batch", "latest_modbus_fields", "physical_metadata_reports"}


class CurrentEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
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
        """)
        def rows(sql, params=()):
            sql = sql.replace("STRAIGHT_JOIN", "JOIN").replace("%s", "?").replace(" <=> ", " IS ")
            sql = sql.replace("TIMESTAMPDIFF(SECOND,m.observed_at_utc,UTC_TIMESTAMP(6))", "0")
            return [dict(r) for r in self.db.execute(sql, params)]
        source = ast.parse(APP.read_text(encoding="utf-8"))
        nodes = [n for n in source.body if isinstance(n, ast.FunctionDef) and n.name in FUNCTIONS]
        self.assertEqual(len(nodes), len(FUNCTIONS))
        self.ns = {"rows": rows, "Decimal": Decimal,
                   "LIVE_FIELD_REPORTS": {"p3_0211":("load_power","Load","W","кВт")},
                   "PARALLEL_SIGNAL_KEYS":("load_power",), "json":json, "re":re,
                   "METADATA_REPORTS":{"p3_0119":("bms_current","bms_current_report")}}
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

    def test_current_revision_passes(self):
        self.assertEqual(self.projected()[0]["value_decimal"],Decimal("1.234"))
        self.assertEqual(self.batch()[0]["value_decimal"],Decimal("1.234"))
        self.assertEqual(self.verified(),1)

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
        self.db.execute("INSERT INTO rakurs_samples VALUES(1,7,'2026-12-06T11:00:00',2.222,'good','rakurs_verified_decoder')")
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
        self.db.execute("UPDATE rakurs_decoded_evidence SET signal_id=7")
        self.assertEqual(load(1,("bms_current",)),{})
        self.db.execute("UPDATE rakurs_decoded_evidence SET signal_id=NULL,mapping_revision='old'")
        self.assertEqual(load(1,("bms_current",)),{})

    def test_legacy_null_source_does_not_gain_verified_provenance(self):
        self.db.execute("DELETE FROM rakurs_decoded_evidence")
        self.db.execute("UPDATE rakurs_samples SET ingest_source=NULL")
        self.assertEqual(self.projected(),[])
        self.assertIsNone(self.batch()[0]["ingest_source"])


if __name__ == "__main__":
    unittest.main()
