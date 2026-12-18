"""Run the guided import UI contract tests under the existing Python suite."""
from pathlib import Path
import shutil
import subprocess
import unittest


class GuidedImportTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js required")
    def test_guided_import_contract(self):
        script = Path(__file__).with_suffix(".cjs")
        subprocess.run(["node", "--test", str(script)], check=True, timeout=30)


if __name__ == "__main__":
    unittest.main()
