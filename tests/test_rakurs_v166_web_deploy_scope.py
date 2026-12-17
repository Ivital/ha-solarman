"""Exercise the exact web release scope guard without sudo, services or MySQL."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
PREFIX="deploy/rakurs/standalone"
HELPER=ROOT/PREFIX/"ops/deploy_v166_web_main.sh"
CI=ROOT/"tools/ci_changed.py"

class WebDeployScope(unittest.TestCase):
    def test_reviewed_ci_only_blob_not_a_runtime_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo=Path(tmp)
            def git(*args):
                return subprocess.check_output(["git","-C",tmp,*args],text=True,stderr=subprocess.STDOUT).strip()
            def put(path,content):
                p=repo/path
                p.parent.mkdir(parents=True,exist_ok=True)
                p.write_bytes(content if isinstance(content,bytes) else content.encode())
            def commit(message):
                git("add",".")
                git("commit","-qm",message)
                return git("rev-parse","HEAD")
            git("init","-q")
            git("config","user.name","RAKURS CI")
            git("config","user.email","ci@example.invalid")
            put(PREFIX+"/app.py","old\n")
            put("tools/ci_changed.py","old\n")
            base=commit("baseline")
            put(PREFIX+"/app.py","new\n")
            put(PREFIX+"/ops/web-release.txt",f"base={base}\napp.py\n")
            put("tools/ci_changed.py",CI.read_bytes())
            good=commit("reviewed CI-only transition")
            setup=HELPER.read_text().split('\nif [[ "${1:-}" != --root ]]; then',1)[0]
            def guard(sha):
                return subprocess.run(["bash","-c",setup+'''
gituser(){ git -C "$REPO" "$@"; }
REPO=$1
load_plan "$2"
printf 'RUNTIME=%s\n' "${FILES[@]}"
''',"guard",tmp,sha],text=True,capture_output=True)
            result=guard(good)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertIn("CI_ONLY_NOT_DEPLOYED=tools/ci_changed.py",result.stdout)
            self.assertEqual([line for line in result.stdout.splitlines() if line.startswith("RUNTIME=")],["RUNTIME=app.py"])
            # Even a reviewed blob must remain a non-executable repository tool.
            git("update-index","--chmod=+x","tools/ci_changed.py")
            git("commit","-qm","unreviewed executable mode")
            result=guard(git("rev-parse","HEAD"))
            self.assertNotEqual(result.returncode,0)
            git("reset","--hard",good)
            put("tools/other.py","not allowed\n")
            bad=commit("unreviewed tool")
            result=guard(bad)
            self.assertNotEqual(result.returncode,0)
            self.assertIn("OUT_OF_SCOPE=tools/other.py",result.stdout)
            git("reset","--hard",good)
            put("tools/ci_changed.py","unreviewed replacement\n")
            bad=commit("unreviewed CI blob")
            result=guard(bad)
            self.assertNotEqual(result.returncode,0)
            self.assertIn("OUT_OF_SCOPE=tools/ci_changed.py",result.stdout)

if __name__=="__main__":
    unittest.main()
