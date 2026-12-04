"""Test real Linux exchanges and the actual deployment rollback function."""
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
SCRIPT=ROOT/"deploy/rakurs/standalone/deploy_parallel_ui.sh"
HELPER=SCRIPT.with_name("release_exchange.py")
spec=importlib.util.spec_from_file_location("release_exchange",HELPER)
exchange=importlib.util.module_from_spec(spec)
spec.loader.exec_module(exchange)


class ReleaseRollbackTests(unittest.TestCase):
    def exercise(self, phase, failure=False, weather_changed=True):
        source=SCRIPT.read_text()
        function=source[source.index("restore_exchange() {"):source.index("trap 'rollback $?'",source.index("restore_exchange() {"))]
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            target,stage,public,static_stage,backup=[root/n for n in ("target","stage","public","static-stage","backup")]
            for d in (target,stage,public,static_stage,backup):d.mkdir()
            (target/"app.py").write_text("original")
            (target/"app.js").symlink_to("app.py")
            (stage/"app.py").write_text("candidate")
            (stage/"added.py").write_text("candidate")
            (public/"old.js").write_text("old")
            (static_stage/"new.js").write_text("new")
            vhost=root/"vhost"
            vhost.write_text("candidate vhost")
            (backup/"rakurs-https.conf").write_text("original vhost")
            old,new=exchange.identity(target),exchange.identity(stage)
            static_old,static_new=exchange.identity(public),exchange.identity(static_stage)
            if phase>=1:exchange.exchange(target,stage,old,new)
            if phase>=2:exchange.exchange(public,static_stage,static_old,static_new)
            if failure:
                # An unexpected directory identity cannot be restored safely.
                stage.rename(root/"unexpected-original")
                stage.mkdir()
            log=root/"service.log"
            dropin=root/"59-weather-cache.conf"
            dropin.write_text("[Service]\nCacheDirectory=rakurs-weather\n")
            script=r'''
set -Eeuo pipefail
TARGET="$1"; BACKEND_STAGE="$2"; PUBLIC_STATIC="$3"; STATIC_STAGE="$4"
BACKUP="$5"; VHOST="$6"; LOG="$7"; EXCHANGE="$8"
BACKEND_OLD_ID="$9"; BACKEND_NEW_ID="${10}"; STATIC_OLD_ID="${11}"; STATIC_NEW_ID="${12}"
VHOST_CHANGED=YES
WEATHER_DROPIN="${13}"; WEATHER_DROPIN_CHANGED="${14}"
systemctl() { printf '%s\n' "$*" >> "$LOG"; return 0; }
nginx() { return 0; }
sudo() {
  if [[ "$1" == systemctl || "$1" == nginx ]]; then "$@"; return; fi
  command "$@"
}
'''+"\n"+function+"\nrollback 42\n"
            result=subprocess.run(["bash","-c",script,"_",str(target),str(stage),str(public),str(static_stage),str(backup),str(vhost),str(log),str(HELPER),old,new,static_old,static_new,str(dropin),"YES" if weather_changed else "NO"],capture_output=True,text=True,timeout=15)
            self.assertEqual(result.returncode,42,result.stderr)
            self.assertEqual(vhost.read_text(),"original vhost")
            self.assertEqual((public/"old.js").read_text(),"old")
            self.assertEqual(exchange.identity(public),static_old)
            service=log.read_text()
            self.assertIn("stop rakurs-standalone.service",service)
            self.assertEqual(dropin.exists(),not weather_changed)
            self.assertEqual("daemon-reload" in service,weather_changed)
            if failure:
                self.assertIn("RELEASE_ROLLBACK=FAIL",result.stderr)
                self.assertNotIn("RELEASE_ROLLBACK=PASS",result.stderr)
                self.assertNotIn("restart rakurs-standalone.service",service)
            else:
                self.assertEqual(exchange.identity(target),old)
                self.assertEqual(exchange.identity(stage),new)
                self.assertEqual((target/"app.py").read_text(),"original")
                self.assertEqual((target/"app.js").readlink(),Path("app.py"))
                self.assertFalse((target/"added.py").exists())
                self.assertIn("RELEASE_ROLLBACK=PASS",result.stderr)
                self.assertIn("restart rakurs-standalone.service",service)

    def test_recovery_at_each_exchange_boundary(self):
        for phase in (0,1,2):
            with self.subTest(phase=phase):self.exercise(phase)

    def test_preserve_preexisting_weather_dropin(self):
        self.exercise(2,weather_changed=False)

    def test_unexpected_identity_fails_closed(self):
        self.exercise(2,failure=True)

    def test_reject_wrong_inode_and_symlink(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            left,right=root/"left",root/"right"
            left.mkdir();right.mkdir()
            with self.assertRaises(ValueError):
                exchange.exchange(left,right,"0:0",exchange.identity(right))
            link=root/"link";link.symlink_to(left,target_is_directory=True)
            with self.assertRaises(ValueError):exchange.identity(link)


if __name__=="__main__":
    unittest.main()
