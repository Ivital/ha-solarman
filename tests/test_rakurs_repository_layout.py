"""Keep the standalone repository independent of the retired integration."""
import ast
import hashlib
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
RAKURS = ROOT / "deploy/rakurs"
APP = RAKURS / "standalone"


class RakursRepositoryLayoutTest(unittest.TestCase):
    def test_removed_integration_paths_stay_absent(self):
        for name in ("custom_components", "hacs.json", "deploy/compose.yaml",
                     ".github/workflows/ha.yaml", ".github/workflows/assets.yaml",
                     "deploy/rakurs/standalone/retire_homeassistant.sh",
                     "deploy/rakurs/standalone/remove_legacy_ha_now.sh",
                     "deploy/rakurs/standalone/migrate_rakurs.sh"):
            self.assertFalse((ROOT / name).exists(), name)

    def test_standalone_has_no_integration_import(self):
        for path in APP.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
                if isinstance(node, ast.Import):
                    names = [x.name for x in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                else:
                    continue
                for name in names:
                    self.assertNotIn(name.split(".")[0], {"homeassistant", "custom_components"}, str(path))

    def test_reference_is_exact_original_data(self):
        data = (RAKURS / "reference/deye_p3.yaml").read_bytes()
        blob = b"blob " + str(len(data)).encode() + b"\0" + data
        self.assertEqual(hashlib.sha1(blob).hexdigest(), "0870d220f4ffcfa8d32ba01b3f71a44988860c24")
        self.assertTrue((ROOT / "license").is_file())

    def test_runtime_layout_sources_exist(self):
        layout = json.loads((APP / "ops/runtime-layout.json").read_text())
        for role, spec in layout["roles"].items():
            if role == "rollup":
                continue
            for name in spec["files"]:
                path = APP / ("static/" + name if role == "public" else name)
                self.assertTrue(path.is_file(), str(path))
