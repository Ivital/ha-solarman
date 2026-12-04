"""Legacy production generators must refuse writes before opening a DB."""
import subprocess
import sys
import unittest
from pathlib import Path

BASE=Path(__file__).resolve().parents[1]/"deploy"/"rakurs"/"standalone"

class ProductionArchiveTests(unittest.TestCase):
    def test_synthetic_cli_write_modes_retired(self):
        for name,flag in (
            ("rebuild_generated_archive.py","--apply"),
            ("seed_two_parallel_demo.py","--execute"),
            ("simulate_deye_once.py","--execute"),
            ("append_deye_history_72h.py","--execute"),
        ):
            with self.subTest(script=name):
                run=subprocess.run([sys.executable,str(BASE/name),flag],
                    capture_output=True,text=True,timeout=15)
                self.assertNotEqual(run.returncode,0)
                self.assertIn("synthetic write mode retired",run.stderr)
                self.assertNotIn("password",run.stdout.lower())

if __name__=="__main__":
    unittest.main()
