"""Isolated execution of the actual deployment rollback function.

No sudo, production paths, database access, or service operations.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
SCRIPT=ROOT/"deploy/rakurs/standalone/deploy_parallel_ui.sh"


class ReleaseRollbackTests(unittest.TestCase):
    def exercise(self, failure=False):
        source=SCRIPT.read_text()
        function=source[source.index("rollback() {"):source.index("trap 'rollback $?'",source.index("rollback() {"))]
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            target=root/"target"
            backup=root/"backup"
            public=root/"public"
            for d in (target,backup,public,backup/"static-public"):
                d.mkdir()
            (backup/"app.py").write_text("original")
            (backup/"app.js").symlink_to("app.py")
            (target/"app.py").write_text("candidate")
            (target/"app.js").write_text("candidate")
            (target/"added.py").write_text("candidate")
            (backup/"retired.js").write_text("retired")
            (backup/"rakurs-https.conf").write_text("original vhost")
            vhost=root/"vhost"
            vhost.write_text("candidate vhost")
            (backup/"static-public"/".rakurs-static-managed").touch()
            (backup/"static-public"/"old.js").write_text("old")
            (public/"new.js").write_text("new")
            stage=root/"stage"
            stage.mkdir()
            service_log=root/"service.log"
            script=r'''
set -Eeuo pipefail
TARGET="$1"; BACKUP="$2"; PUBLIC_STATIC="$3"; VHOST="$4"; STATIC_STAGE="$5"; LOG="$6"; FAIL="$7"
FILES=(app.py app.js added.py)
RETIRED=(retired.js)
STATIC_MOVED=YES; STATIC_INSTALLED=YES; VHOST_CHANGED=YES
systemctl() { printf '%s\n' "$*" >> "$LOG"; return 0; }
nginx() { return 0; }
sudo() {
  if [[ "$1" == systemctl || "$1" == nginx ]]; then "$@"; return; fi
  if [[ "$FAIL" == yes && "$1" == cp && "${@: -1}" == "$TARGET/app.py" ]]; then return 1; fi
  command "$@"
}
''' + "\n" + function + "\nrollback 42\n"
            result=subprocess.run(["bash","-c",script,"_",str(target),str(backup),str(public),str(vhost),str(stage),str(service_log),"yes" if failure else "no"],capture_output=True,text=True,timeout=15)
            self.assertEqual(result.returncode,42,result.stderr)
            self.assertEqual((target/"app.js").readlink(),Path("app.py"))
            self.assertFalse((target/"added.py").exists())
            self.assertEqual((target/"retired.js").read_text(),"retired")
            self.assertEqual(vhost.read_text(),"original vhost")
            self.assertEqual((public/"old.js").read_text(),"old")
            self.assertEqual((backup/"static-public-failed"/"new.js").read_text(),"new")
            self.assertTrue((backup/"static-stage-failed").is_dir())
            service=service_log.read_text()
            self.assertIn("stop rakurs-standalone.service",service)
            if failure:
                self.assertIn("RELEASE_ROLLBACK=FAIL",result.stderr)
                self.assertNotIn("RELEASE_ROLLBACK=PASS",result.stderr)
                self.assertNotIn("restart rakurs-standalone.service",service)
            else:
                self.assertEqual((target/"app.py").read_text(),"original")
                self.assertIn("RELEASE_ROLLBACK=PASS",result.stderr)
                self.assertIn("restart rakurs-standalone.service",service)

    def test_restore_files_links_and_static(self):
        self.exercise()

    def test_restore_failure_is_not_reported_successful(self):
        self.exercise(failure=True)


if __name__=="__main__":
    unittest.main()
