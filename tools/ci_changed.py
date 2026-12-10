"""PR-only checks. Full suite remains mandatory on main and manual release runs."""
from pathlib import Path
import os
import re
import subprocess
import sys

def run(*args):
    print("+", " ".join(map(str,args)), flush=True)
    subprocess.run(list(map(str,args)),check=True)

def main():
    base=os.environ["PR_BASE_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}",base):
        raise ValueError("Expected exact PR base")
    raw=subprocess.check_output(["git","diff","--name-only","--diff-filter=ACMR","-z",base,"HEAD"])
    paths=[Path(os.fsdecode(x)) for x in raw.split(b"\0") if x]
    pytests=set()
    jstests=set()
    browser={"test_rakurs_v7_visual.py","test_rakurs_v87_flow_directions.py","test_rakurs_v7_app_e2e.py","test_rakurs_v86_10_live_refresh.py"}
    yaml=[]
    for path in paths:
        if path.is_absolute() or ".." in path.parts or not path.is_file():
            raise ValueError(f"Invalid changed file: {path}")
        ext=path.suffix
        if ext==".py":
            run(sys.executable,"-m","py_compile",path)
            if path.parent==Path("tests") and path.name.startswith("test_") and path.name not in browser:
                pytests.add(path.name)
            if path.parts[:2]==("deploy","rakurs"):
                pytests.update(p.name for p in Path("tests").glob("test_*"+path.stem+"*.py") if p.name not in browser)
                if path.name=="app.py":
                    pytests.update(("test_rakurs_energy_period_api.py","test_rakurs_v171_archive_integrity.py","test_rakurs_v171_rollup_store.py"))
        elif ext==".js":
            run("node","--check",path)
            if path.parent==Path("tests") and path.name.startswith("test_rakurs"):
                jstests.add(path.name)
            if "static" in path.parts:
                jstests.update(("test_rakurs_v7_model.js","test_rakurs_common_overview_history.js","test_rakurs_clarity_ui.js","test_rakurs_v172_site_history.js"))
        elif ext==".sh":
            run("bash","-n",path)
        elif ext in (".yaml",".yml"):
            yaml.append(path)
        elif ext==".timer":
            for line in path.read_text().splitlines():
                if line.startswith("OnCalendar="):
                    run("systemd-analyze","calendar",line.split("=",1)[1])
    if pytests or yaml:
        run(sys.executable,"-m","pip","install","PyYAML>=6,<7","-r","deploy/rakurs/standalone/requirements.txt")
    if yaml:
        import yaml as parser
        for path in yaml:
            parser.safe_load(path.read_text())
    for name in sorted(pytests):
        run(sys.executable,"-m","unittest","discover","-s","tests","-p",name,"-v")
    for name in sorted(jstests):
        run("node",Path("tests")/name)
    print(f"PR_TARGETED_PASS files={len(paths)} python_suites={len(pytests)} js_suites={len(jstests)}; full release suite on main only")

if __name__=="__main__":
    main()
