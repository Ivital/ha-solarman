"""Pin the UI-only release scope and exercise the shell parser."""
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "deploy/rakurs/standalone/ops/deploy_import_ui_main.sh"


class ImportUIDeployScope(unittest.TestCase):
    def test_scope(self):
        source = HELPER.read_text()
        subprocess.run(["bash", "-n", str(HELPER)], check=True)
        files = re.search(r"^FILES=\(([^)]*)\)$", source, re.M).group(1).split()
        self.assertEqual(files, [
            "templates/index.html", "static/rakurs-system-routes.js",
            "static/app.js", "static/app-stable-20261124.js",
            "static/app-parallel-twin-20261125.js",
        ])
        self.assertIn("BASE=64c450a93e41963c70876fe4b053f7ba92dc3ff6", source)
        self.assertIn("GRID=f3bff3da8b54c2cc385b266c02a271e140013a14", source)
        self.assertIn("BACKEND_BASELINE_MISMATCH", source)
        self.assertIn("BACKEND_RELEASE_MISMATCH", source)
        self.assertIn("verify_files base", source)
        self.assertIn("verify_files new", source)
        self.assertIn("IMPORT_UI_ROLLBACK=PASS", source)
        self.assertIn("IMPORT_TIMER_ENABLED=NO ARCHIVE_WRITES=0", source)
        self.assertNotRegex(source, r"systemctl (?:enable|disable|restart|start|stop) \"\$(?:SOCKET|DISPATCH|TIMER|WORKER)\"")
        self.assertNotIn("mysql.exe", source)
        self.assertNotIn("CREATE USER", source)


if __name__ == "__main__":
    unittest.main()
