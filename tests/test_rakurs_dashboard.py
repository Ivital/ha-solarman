"""RAKURS read-only catalog and archival schema integrity."""
import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
RAKURS = ROOT / "deploy" / "rakurs"


class RakursDashboardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads(
            (RAKURS / "signal_catalog.json").read_text(encoding="utf-8")
        )


    def test_catalog_unique_and_read_only(self):
        items = [
            item for group in self.catalog["groups"].values()
            for item in group
        ]
        self.assertEqual(len(items), self.catalog["all_metric_count"])
        self.assertGreaterEqual(len(items), 300)
        self.assertEqual(len(items), len({item["entity_id"] for item in items}))
        self.assertTrue(all(
            item["status"] in {"planned_unverified", "optional_unverified"}
            for item in items
        ))
        self.assertEqual(len(items), len({item["key"] for item in items}))
        self.assertTrue(all(item["source_profile"] for item in items))
        self.assertTrue(self.catalog["read_only"])

    def test_reference_names_exist_in_profile(self):
        source = (
            RAKURS / "reference" / "deye_p3.yaml"
        ).read_text(encoding="utf-8")
        declared = {
            line.split("name:", 1)[1].strip().strip("\"'")
            for line in source.splitlines()
            if line.strip().startswith("- name:")
        }
        referenced = {
            item["source_profile"]
            for group in self.catalog["groups"].values()
            for item in group
        }
        self.assertEqual(referenced - declared, set())


    def test_long_term_archive_schema_is_not_activated(self):
        sql = (RAKURS / "archive_schema.sql").read_text(encoding="utf-8")
        for table in ("devices", "signals", "samples", "device_events", "ingest_batches"):
            self.assertIn("CREATE TABLE IF NOT EXISTS " + table, sql)
        self.assertIn("PRIMARY KEY (device_id, signal_id, observed_at_utc)", sql)
        self.assertNotIn("DROP TABLE", sql)
        self.assertNotIn("DELETE FROM", sql)
