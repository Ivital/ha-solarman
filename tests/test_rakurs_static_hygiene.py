"""Prevent accidental removal of RAKURS static aliases."""
import hashlib
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "deploy/rakurs/standalone"
STATIC = APP / "static"


class RakursStaticHygieneTest(unittest.TestCase):
    def test_canonical_app_aliases_are_identical(self):
        names = [
            "app-parallel-twin-20261125.js",
            "app.js",
            "app-stable-20261124.js",
        ]
        hashes = {hashlib.sha256((STATIC / name).read_bytes()).hexdigest() for name in names}
        self.assertEqual(len(hashes), 1)

    def test_canonical_aliases_are_explicitly_managed(self):
        layout = json.loads((APP / "ops/runtime-layout.json").read_text())
        files = layout["roles"]["web"]["files"]
        self.assertTrue(all("static/" + name in files for name in (
            "app-parallel-twin-20261125.js", "app.js", "app-stable-20261124.js")))
        self.assertIn("app.js", layout["aliases"]["web"])
        self.assertIn("app-stable-20261124.js", layout["aliases"]["web"])

    def test_removed_assets_stay_removed(self):
        removed = (
            "app-parallel-20261124.js",
            "app-parallel-archive-20261124.js",
            "parallel-archive-20261124.css",
            "parallel-ui-20261124.css",
            "rakurs-energy-board-20261126.js",
            "rakurs-energy-board-20261126.css",
        )
        layout = json.loads((APP / "ops/runtime-layout.json").read_text())
        managed = {f for role in layout["roles"].values() for f in role.get("files", [])}
        for name in removed:
            with self.subTest(name=name):
                self.assertFalse((STATIC / name).exists())
                self.assertNotIn("static/" + name, managed)
                self.assertNotIn(name, managed)

    def test_live_bundles_have_no_energy_board_code(self):
        for name in ("app-parallel-twin-20261125.js", "app.js", "app-stable-20261124.js"):
            with self.subTest(name=name):
                text = (STATIC / name).read_text(encoding="utf-8")
                self.assertNotIn("RakursEnergyBoard", text)
                self.assertNotIn("energyBoardMode", text)
                self.assertNotIn("energy-board", text)

    def test_live_bundles_have_no_legacy_overview_helpers(self):
        names = (
            "overviewInsights", "overviewQuickLinks", "overviewHero",
            "dashboardConfigurator", "dashboardMetrics", "dashboardSavedKeys",
            "detailMetric", "metricCard", "flowNode", "energyFlow",
        )
        for bundle in ("app-parallel-twin-20261125.js", "app.js", "app-stable-20261124.js"):
            text = (STATIC / bundle).read_text(encoding="utf-8")
            for name in names:
                with self.subTest(bundle=bundle, name=name):
                    self.assertNotIn(name, text)

    def test_retired_assets_are_not_referenced_by_active_templates(self):
        templates = "\n".join(p.read_text() for p in (APP / "templates").glob("*.html"))
        for name in (
            "app-parallel-20261124.js",
            "app-parallel-archive-20261124.js",
            "parallel-archive-20261124.css",
            "parallel-ui-20261124.css",
            "rakurs-energy-board-20261126.js",
            "rakurs-energy-board-20261126.css",
        ):
            with self.subTest(name=name):
                self.assertNotIn("/static/" + name, templates)
