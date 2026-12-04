"""Offline security contract for V65 isolated agent preparation."""
from pathlib import Path
import subprocess
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/"deploy/rakurs/standalone"
sys.path.insert(0,str(BASE))
from provision_mysql_ingest import grants, account, check_version, READ_TABLES, APPEND_TABLES


class IsolatedPollerTests(unittest.TestCase):
    def test_unit_isolated_runtime_and_credentials(self):
        unit=(BASE/"rakurs-poller.service").read_text()
        for line in (
            "User=rakurs-poller",
            "Group=rakurs-poller",
            "WorkingDirectory=/opt/rakurs-poller",
            "ConditionPathExists=/etc/rakurs-poller/commissioned",
            "Environment=RAKURS_INGEST_PASSWORD_FILE=/etc/rakurs-poller/mysql_password",
            "Environment=RAKURS_MYSQL_CA_FILE=/etc/rakurs-poller/mysql-ca.pem",
            "Environment=RAKURS_MYSQL_REQUIRE_TLS=1",
            "ExecStart=/opt/rakurs-poller/.venv/bin/python -m standalone.poll_worker --run",
            "InaccessiblePaths=/etc/rakurs /var/lib/rakurs /opt/rakurs",
            "ProtectSystem=strict",
        ):
            self.assertIn(line,unit)
        self.assertIn("Environment=RAKURS_ALLOWED_GATEWAY_IPS=\n",unit)

    def test_preparation_check_never_installs_or_starts(self):
        script=BASE/"prepare_poller.sh"
        subprocess.run(["bash","-n",str(script)],check=True)
        out=subprocess.check_output(["bash",str(script),"--check"],text=True)
        self.assertIn("POLLER_PREPARATION_CHECK=COMPLETE",out)
        self.assertIn("SERVICE_STARTED=NO MODBUS_COMMANDS=0 MYSQL_WRITES=0",out)
        text=script.read_text()
        self.assertIn("--no-index",text)
        self.assertIn("--only-binary=:all:",text)
        self.assertIn('sudo chmod -R a+rX,go-w "$runtime"',text)
        self.assertIn('sudo -u rakurs-poller test -x "$runtime/.venv/bin/python"',text)
        self.assertIn('sudo -u rakurs-poller test ! -w "$runtime/.venv"',text)
        self.assertIn("provision_mysql_ingest.py",text)
        self.assertNotIn("systemctl start ",text)
        self.assertNotIn("systemctl enable ",text)
        self.assertNotIn("usermod -aG rakurs ",text)

    def test_grants_scope_and_minimum_mysql_version(self):
        sql=grants()
        self.assertEqual(len(sql),len(READ_TABLES)+len(APPEND_TABLES)+1)
        self.assertEqual(account(),"'rakurs_ingest'@'192.168.5.31'")
        self.assertTrue(all("TO "+account() in x for x in sql))
        self.assertEqual(sum("GRANT UPDATE" in x for x in sql),1)
        self.assertNotIn("rakurs.rakurs_samples ", "\n".join(sql))
        self.assertNotIn("rakurs.rakurs_users ", "\n".join(sql))
        self.assertNotIn("GRANT DELETE", "\n".join(sql))
        check_version("8.0.22")
        check_version("8.4.0")
        for version in ("8.0.21","5.7.44","10.11.6-MariaDB"):
            with self.assertRaises(RuntimeError):
                check_version(version)
        with self.assertRaises(ValueError):
            account("%")


if __name__=="__main__":
    unittest.main()
