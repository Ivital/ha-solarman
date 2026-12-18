"""Deployment gates must distinguish static services from enabled triggers."""
from pathlib import Path
import subprocess
import unittest
import tempfile
import socket

OPS = Path(__file__).resolve().parents[1] / "deploy/rakurs/standalone/ops"


class ImportSystemdTests(unittest.TestCase):
    def test_enablement_checks(self):
        expected = {
            "rakurs-import-worker.service": "static",
            "rakurs-import-dispatch.service": "static",
            "rakurs-import-worker.timer": "disabled",
            "rakurs-import-dispatch.socket": "disabled",
        }
        for script in ("prepare_import_services_main.sh", "deploy_import_web_main.sh"):
            source = (OPS / script).read_text()
            start = source.index('    state=$(systemctl is-enabled "$u"')
            end = source.index("    esac", start) + len("    esac")
            gate = source[start:end]
            for unit, correct in expected.items():
                for state in ("static", "disabled", "enabled", "enabled-runtime",
                              "masked", "not-found", "indirect", "alias", ""):
                    with self.subTest(script=script, unit=unit, state=state):
                        # Match systemctl's exit statuses: static is successful,
                        # disabled is not. The gate must check the actual state.
                        mock = 'systemctl() { printf "%s\\n" "$STATE"; [[ "$STATE" == static || "$STATE" == enabled ]]; }'
                        proc = subprocess.run(
                            ["bash", "-euc", 'u=$1; STATE=$2; ' + mock + "\n" + gate,
                             "gate", unit, state], capture_output=True, text=True)
                        self.assertEqual(proc.returncode == 0, state == correct, proc.stdout)

    def test_socket_condition_checks_socket_not_regular_file(self):
        unit = (OPS / "systemd/rakurs-import-worker.service").read_text()
        self.assertNotIn("ConditionPathIsSocket=", unit)
        self.assertIn("ExecCondition=/usr/bin/test -S /run/rakurs-import-dispatch/dispatch.sock", unit)
        self.assertLess(unit.index("ExecCondition="), unit.index("ExecStart="))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dispatch.sock"
            def check():
                return subprocess.run(["/usr/bin/test", "-S", str(path)]).returncode
            self.assertNotEqual(check(), 0)
            path.touch()
            self.assertNotEqual(check(), 0)
            path.unlink()
            with socket.socket(socket.AF_UNIX) as sock:
                sock.bind(str(path))
                self.assertEqual(check(), 0)


if __name__ == "__main__":
    unittest.main()
