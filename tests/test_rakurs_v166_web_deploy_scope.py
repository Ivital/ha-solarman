"""Exercise the exact web release scope guard without sudo, services or MySQL."""
from pathlib import Path
import json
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

    def test_blueprint_files_are_allowed_only_as_regular_additions_or_modifications(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo=Path(tmp)
            def git(*args):
                return subprocess.check_output(["git","-C",tmp,*args],text=True,stderr=subprocess.STDOUT).strip()
            def put(path,content):
                p=repo/path
                p.parent.mkdir(parents=True,exist_ok=True)
                p.write_text(content,encoding="utf-8")
            def commit(message):
                git("add",".")
                git("commit","-qm",message)
                return git("rev-parse","HEAD")
            def guard(sha):
                return subprocess.run(["bash",str(HELPER),"--check-plan",sha],cwd=tmp,text=True,capture_output=True)
            git("init","-q")
            git("config","user.name","RAKURS CI")
            git("config","user.email","ci@example.invalid")
            put(PREFIX+"/app.py","old\n")
            put(PREFIX+"/core_blueprint.py","old\n")
            base=commit("baseline")
            put(PREFIX+"/app.py","new\n")
            put(PREFIX+"/core_blueprint.py","new\n")
            put(PREFIX+"/parallel_blueprint.py","new\n")
            put(PREFIX+"/ops/web-release.txt",f"base={base}\napp.py\ncore_blueprint.py\nparallel_blueprint.py\n")
            good=commit("blueprint release")
            result=guard(good)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertIn("NEW_WEB_FILE=parallel_blueprint.py",result.stdout)
            self.assertNotIn("NEW_WEB_FILE=core_blueprint.py",result.stdout)
            self.assertIn("WEB_RELEASE_PLAN=PASS",result.stdout)
            git("update-index","--chmod=+x",PREFIX+"/parallel_blueprint.py")
            git("commit","-qm","unapproved executable")
            self.assertNotEqual(guard(git("rev-parse","HEAD")).returncode,0)
            git("reset","--hard",good)
            put(PREFIX+"/unknown_blueprint.py","new\n")
            put(PREFIX+"/ops/web-release.txt",f"base={base}\napp.py\ncore_blueprint.py\nparallel_blueprint.py\nunknown_blueprint.py\n")
            result=guard(commit("unapproved module"))
            self.assertNotEqual(result.returncode,0)
            self.assertIn("UNSUPPORTED_WEB_FILE=unknown_blueprint.py",result.stdout)

    def test_systemd_unit_is_admitted_by_manifest_preflight(self):
        source=HELPER.read_text()
        manifest_loop=source.split('for entry in "${FILES[@]}"; do',1)[1].split('done',1)[0]
        self.assertIn('rakurs-standalone.service)',manifest_loop)
        self.assertIn('f2a924654fc0e3027d3af8610536b165066b10d5',manifest_loop)
        self.assertIn('217a6e95113845df71514b7f743d712c06926f54',manifest_loop)

    def test_service_baseline_accepts_only_removed_jsonl_inbox_directives(self):
        source=HELPER.read_text()
        start=source.index("prepare_service_baseline(){")
        end=source.index("\n}\n",start)+2
        function=source[start:end]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            base=root/"base.service"
            installed=root/"installed.service"
            accepted=root/"accepted.service"
            content=("Before=yes\n"
                     "StateDirectory=rakurs-jsonl-inbox\n"
                     "StateDirectoryMode=0700\n"
                     "Environment=RAKURS_JSONL_INBOX=/var/lib/rakurs-jsonl-inbox\n"
                     "After=yes\n")
            base.write_text(content,encoding="utf-8")
            installed.write_text("Before=yes\nAfter=yes\n",encoding="utf-8")
            command=function+"\nprepare_service_baseline \"$1\" \"$2\" \"$3\""
            good=subprocess.run(["bash","-c",command,"test",str(base),str(installed),str(accepted)],capture_output=True,text=True)
            self.assertEqual(good.returncode,0,good.stdout+good.stderr)
            self.assertEqual(accepted.read_text(encoding="utf-8"),installed.read_text(encoding="utf-8"))
            installed.write_text("Before=yes\nUnexpected=yes\nAfter=yes\n",encoding="utf-8")
            bad=subprocess.run(["bash","-c",command,"test",str(base),str(installed),str(accepted)],capture_output=True,text=True)
            self.assertNotEqual(bad.returncode,0)
            self.assertFalse(accepted.exists())

    def test_service_unit_activation_guard_reads_manifest_files(self):
        source=HELPER.read_text()
        start=source.index("service_unit_in_plan(){")
        end=source.index("\n}\n",start)+2
        function=source[start:end]
        present=subprocess.run(["bash","-c",function+'\nFILES=(app.py rakurs-standalone.service)\nservice_unit_in_plan'],capture_output=True,text=True)
        self.assertEqual(present.returncode,0,present.stdout+present.stderr)
        absent=subprocess.run(["bash","-c",function+'\nFILES=(app.py)\nservice_unit_in_plan'],capture_output=True,text=True)
        self.assertNotEqual(absent.returncode,0)
    def test_runtime_layout_names_all_blueprint_modules(self):
        layout=json.loads((ROOT/PREFIX/"ops/runtime-layout.json").read_text())
        expected={p.name for p in (ROOT/PREFIX).glob("*_blueprint.py")}
        expected.add("domain_blueprints.py")
        self.assertTrue(expected.issubset(set(layout["roles"]["web"]["files"])))

    def test_current_blueprint_release_plan_from_full_git_history(self):
        manifest=(ROOT/PREFIX/"ops/web-release.txt").read_text().splitlines()
        base=manifest[0].removeprefix("base=")
        if base!="92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e":
            self.skipTest("Later release manifest")
        head=subprocess.check_output(["git","-C",str(ROOT),"rev-parse","HEAD"],text=True).strip()
        available=subprocess.run(["git","-C",str(ROOT),"cat-file","-e",base],capture_output=True)
        if available.returncode:
            self.skipTest("Shallow checkout; the pull request gate uses complete history")
        result=subprocess.run(["bash",str(HELPER),"--check-plan",head],cwd=ROOT,text=True,capture_output=True)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn("WEB_RELEASE_PLAN=PASS",result.stdout)
        lines=result.stdout.splitlines()
        self.assertIn("SYSTEMD_UNIT=rakurs-standalone.service",lines)
        self.assertEqual(sum(line.startswith("NEW_WEB_FILE=") for line in lines),8)
        self.assertIn("PROXY_TEMPLATE=nginx-standalone.conf",lines)
        self.assertIn("PROXY_TEMPLATE=nginx-standalone-static.conf",lines)
        self.assertIn("WEB_FILE=daily_report_cache.py",lines)

if __name__=="__main__":
    unittest.main()
