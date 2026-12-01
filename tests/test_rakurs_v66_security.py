"""Offline V66 security contract; live acceptance is operator-run."""
from pathlib import Path
import subprocess
import unittest

BASE=Path(__file__).resolve().parents[1]/"deploy/rakurs/standalone"

class V66(unittest.TestCase):
    def test_tls_dropin(self):
        self.assertEqual((BASE/"v66-web-tls.conf").read_text().splitlines(),[
            "[Service]","Environment=RAKURS_MYSQL_REQUIRE_TLS=1",
            "Environment=RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem"])
    def test_poller_default_denies_all_except_mysql(self):
        data=(BASE/"v66-poller-hardening.conf").read_text().splitlines()
        self.assertEqual([s for s in data if s.startswith("IPAddressAllow=")],["IPAddressAllow=192.168.5.30/32"])
        for s in ("IPAddressDeny=any","CapabilityBoundingSet=","RestrictNamespaces=true","SystemCallArchitectures=native"):
            self.assertIn(s,data)
    def test_no_worker_start_and_offline_check(self):
        f=BASE/"deploy_v66_security.sh"
        subprocess.run(["bash","-n",str(f)],check=True)
        self.assertIn("V66_OFFLINE_PREFLIGHT=PASS",subprocess.check_output(["bash",str(f),"--check"],text=True))
        text=f.read_text()
        self.assertNotIn("systemctl start \"$poll\"",text)
        self.assertNotIn("systemctl enable",text)
        self.assertIn("SANDBOX_NETWORK_DENIAL=PASS",text)
        self.assertIn("V66_ROLLBACK_STATUS",text)

if __name__=="__main__":
    unittest.main()
