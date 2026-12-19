"""RAKURS must show one operational MySQL view, without legacy test copy."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1] / "deploy" / "rakurs" / "standalone"

class PublicPresentationTests(unittest.TestCase):
    VISIBLE_FILES = (
        "templates/index.html",
        "templates/deye_server.html",
        "static/app-parallel-twin-20261125.js",
        "static/app.js",
        "static/app-stable-20261124.js",
        "static/rakurs-register-routes.js",
        "static/rakurs-event-routes.js",
        "static/rakurs-system-routes.js",
        "static/rakurs-archive-routes.js",
        "static/rakurs-equipment-routes.js",
        "static/rakurs-trend-routes.js",
        "static/rakurs-parallel-routes.js",
    )

    def test_no_test_or_simulation_presentation_in_active_site(self):
        for relative in self.VISIBLE_FILES:
            with self.subTest(path=relative):
                content = (ROOT / relative).read_text(encoding="utf-8")
                # Technical DB fields and legacy device identifiers are not
                # displayed directly; UI copy must never expose test labels.
                self.assertNotRegex(content,
                    r"Тестові дані|Тестовий інвертор|СИМУЛЯЦІЯ|ДЕМО РЕЖИМ")

    def test_all_js_entrypoints_share_single_mode(self):
        active = (ROOT / "static/app-parallel-twin-20261125.js").read_text()
        self.assertNotIn('DEMO_MODE', active)
        self.assertNotIn('FORCE_REAL_MODE', active)
        self.assertIn('deye_inverter_1', active)
        self.assertIn('const base = "/api/v1";', active)
        self.assertIn('const url = base + path + suffix + chartFormat;', active)
        self.assertIn('format=compact-v1', active)
        self.assertIn('decodeChartPayload(await response.json())', active)
        self.assertIn('mode.textContent = empty ? "Очікування показників"', active)
        self.assertIn('mode.textContent = empty ? "Очікування показників" : "Архів MySQL"', active)
        self.assertNotIn("Архів · не верифіковано", active)
        self.assertIn('mode-archive', active)
        self.assertIn('api("/parallel/latest?device="', active)
        parallel = (ROOT / "static/rakurs-parallel-routes.js").read_text()
        self.assertIn('api("/parallel/raw"', parallel)
        for relative in self.VISIBLE_FILES:
            self.assertNotIn('api("/parallel/simulation', (ROOT / relative).read_text())
        for relative in ("static/app.js", "static/app-stable-20261124.js"):
            self.assertEqual((ROOT / relative).read_text(), active)

    def test_server_uses_one_operational_data_mode(self):
        source = "\\n".join(
            (ROOT / relative).read_text()
            for relative in ("app.py", "core_blueprint.py")
        )
        self.assertIn('"mode": "real"', source)
        self.assertIn('SELECT COUNT(*) AS n FROM rakurs_devices', source)
        self.assertIn('SELECT COUNT(DISTINCT signal_id) AS n FROM rakurs_samples', source)
        self.assertIn('WHERE m.device_id=%s', source)
        self.assertIn('def primary_device_id():', source)

    def test_queries_follow_composite_mysql_primary_keys(self):
        code = (ROOT / "app.py").read_text()
        mysql_schema = (ROOT.parent / "archive_mysql_schema.sql").read_text()
        modbus_schema = (ROOT / "modbus_full_schema.sql").read_text()

        sample_definition = mysql_schema.split(
            "CREATE TABLE IF NOT EXISTS rakurs_samples (", 1
        )[1].split(") ENGINE=InnoDB", 1)[0]
        field_definition = modbus_schema.split(
            "CREATE TABLE IF NOT EXISTS rakurs_modbus_field_samples (", 1
        )[1].split(") ENGINE=InnoDB", 1)[0]
        self.assertIn("PRIMARY KEY (device_id, signal_id, observed_at_utc)",
                      sample_definition)
        self.assertIn("PRIMARY KEY (device_id, field_id, observed_at_utc)",
                      field_definition)
        self.assertNotRegex(sample_definition, r"(?m)^\s*id\s+BIGINT")
        self.assertNotRegex(field_definition, r"(?m)^\s*id\s+BIGINT")
        for invalid in (
            "SELECT mx.id FROM rakurs_samples",
            "SELECT ms.id FROM rakurs_modbus_field_samples",
            "SELECT mx.id FROM rakurs_modbus_field_samples",
            "JOIN rakurs_samples AS m ON m.id=",
            "LEFT JOIN rakurs_modbus_field_samples AS m ON m.id=",
            "ORDER BY m.observed_at_utc DESC,m.id DESC",
            "ORDER BY mx.observed_at_utc DESC,mx.id DESC",
            "ORDER BY ms.observed_at_utc DESC,ms.id DESC",
            "FROM rakurs_samples ORDER BY id",
        ):
            with self.subTest(invalid=invalid):
                self.assertNotIn(invalid, code)
        bms = code.split("def bms_latest_records(",1)[1].split('@app.get("/api/v1/bms/cells")',1)[0]
        self.assertIn("FROM rakurs_samples mx FORCE INDEX (PRIMARY)", bms)
        self.assertIn("WHERE mx.device_id=%s AND mx.signal_id=%s", bms)
        self.assertIn("ORDER BY mx.observed_at_utc DESC LIMIT 1", bms)
        self.assertNotIn("mx.signal_id=s.id", bms)
        self.assertNotIn("mx.quality=", bms)
        selected = code.split("def current_selected_signal_rows(",1)[1].split('@app.get("/")',1)[0]
        self.assertIn("m.device_id=%s AND m.signal_id=s.id", selected)
        self.assertIn("AND m.observed_at_utc=(SELECT mx.observed_at_utc", selected)
        self.assertIn("WHERE mx.device_id=%s AND mx.signal_id=s.id", selected)
        self.assertIn("ORDER BY mx.observed_at_utc DESC LIMIT 1", selected)
        self.assertIn("FORCE INDEX (PRIMARY)", selected)
        self.assertIn("FROM rakurs_modbus_field_samples x ", code)
        fields = code.split("def latest_modbus_fields(",1)[1].split("def modbus_coverage(",1)[0]
        self.assertIn("MAX(observed_at_utc) AS latest_at", fields)
        self.assertIn("FROM rakurs_modbus_field_samples FORCE INDEX (PRIMARY) WHERE device_id=%s", fields)
        self.assertIn("GROUP BY device_id,field_id", fields)
        self.assertIn("AS newest ON newest.field_id=f.id", fields)
        self.assertIn("m.device_id=newest.device_id", fields)
        self.assertIn("m.field_id=newest.field_id AND m.observed_at_utc=newest.latest_at", fields)
        self.assertIn("e.mapping_revision=b.mapping_revision", fields)

if __name__ == "__main__":
    unittest.main()
