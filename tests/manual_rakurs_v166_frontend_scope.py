#!/usr/bin/env python3
"""Classify the already captured #302 inventory against the actual release roles.

No re-fetching assets, DB access or hardware IO. Exact direct dependency search
is limited to tracked files, not dynamic code or browser caches.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
from collections import Counter

PREFIX="deploy/rakurs/standalone/"
SOURCE_ONLY={
    "static/rakurs-energy-board-20261126.css",
    "static/rakurs-energy-board-20261126.js",
}
PATTERN="rakurs-energy-board-20261126|RakursEnergyBoard"


def git(*args, allowed=(0,)):
    p=subprocess.run(["git",*args],capture_output=True,text=True,timeout=30)
    if p.returncode not in allowed:
        raise RuntimeError("Git command failed: "+args[0])
    return p.stdout


def emit(key,value):
    print(key,json.dumps(value,ensure_ascii=False,sort_keys=True),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha",required=True)
    parser.add_argument("--report",required=True,type=Path)
    args=parser.parse_args()
    sha=args.sha
    if not re.fullmatch("[0-9a-f]{40}",sha):
        raise ValueError("Invalid source SHA")
    if git("rev-parse","HEAD").strip()!=sha or git("rev-parse","origin/main").strip()!=sha:
        raise ValueError("Installed source SHA changed")
    if git("branch","--show-current").strip()!="main" or git("status","--porcelain"):
        raise ValueError("Checkout must be clean main")
    layout=json.loads(git("show",sha+":"+PREFIX+"ops/runtime-layout.json"))
    web={p for p in layout["roles"]["web"]["files"] if p.startswith(("static/","templates/"))}
    public=set(layout["roles"]["public"]["files"])
    tracked={p.removeprefix(PREFIX) for p in git("ls-tree","-r","--name-only",sha,"--",
             PREFIX+"static",PREFIX+"templates").splitlines()}
    report=args.report.read_text(encoding="utf-8").splitlines()
    summaries=[json.loads(line.partition(" ")[2]) for line in report if line.startswith("FRONTEND_INVENTORY ")]
    if len(summaries)!=1 or summaries[0]["sha"]!=sha:
        raise ValueError("Report does not identify exactly one matching release")
    summary=summaries[0]
    files={}
    for line in report:
        if not line.startswith("FRONTEND_FILE "):
            continue
        item=json.loads(line.partition(" ")[2])
        key=(item["layer"],item["path"])
        if key in files:
            raise ValueError("Duplicate file observation: "+str(key))
        files[key]=item
    expected={("web",p) for p in tracked}|{(layer,p) for layer in ("public","https") for p in public}
    if set(files)!=expected:
        raise ValueError("Incomplete or unexpected inventory")
    def matches(key):
        item=files[key]
        return (item["result"]=="match" and bool(re.fullmatch("[0-9a-f]{64}",item.get("expected_sha256","")))
                and item.get("actual_sha256")==item.get("expected_sha256"))
    required={("web",p) for p in web}|{(layer,p) for layer in ("public","https") for p in public}
    defects=sorted(key for key in required if key not in files or not matches(key))
    excluded=tracked-web
    missing_excluded=sorted(p for p in excluded if files[("web",p)]["result"]=="unavailable"
                            and files[("web",p)].get("error")=="FileNotFoundError")
    all_refs=git("grep","-l","-I","-E",PATTERN,sha,"--",PREFIX,allowed=(0,1)).splitlines()
    runtime_refs=[]
    other_refs=[]
    for row in all_refs:
        path=row.removeprefix(sha+":").removeprefix(PREFIX)
        if path in SOURCE_ONLY:
            continue
        if path.startswith(("static/","templates/")) or ("/" not in path and path.endswith(".py")):
            runtime_refs.append(path)
        else:
            other_refs.append(path)
    aliases=summary["alias_info"]
    alias_bytes=all(aliases[k]["same_bytes"] for k in ("web","public"))
    accepted=(not defects and excluded==SOURCE_ONLY and set(missing_excluded)==SOURCE_ONLY
              and not runtime_refs and not summary["missing_source"] and not summary["web_extra"]
              and not summary["public_extra"] and summary["services_unchanged"]
              and summary["tracked"]==len(tracked) and summary["expected_public"]==len(public)
              and alias_bytes and aliases["public"]["same_inode"])
    emit("FRONTEND_SCOPE",dict(sha=sha,tracked=len(tracked),web_required=len(web),
         public_required=len(public),https_required=len(public),required_matches=len(required)-len(defects),
         required_checks=len(required),defects=defects,source_only=sorted(excluded),
         source_only_absent=missing_excluded,runtime_direct_references=sorted(runtime_refs),
         other_tracked_references=sorted(other_refs),alias_info=aliases,
         web_alias_layout_description=layout["aliases"]["web"],
         web_alias_description_matches=bool(aliases["web"]["same_inode"] and
             aliases["web"]["symlinks"][:2]==[True,True]),
         remote_browser_cache_verified=False,physical_runtime_rechecked=False))
    print("FRONTEND_DEPLOYED_SCOPE="+("PASS" if accepted else "REVIEW"))
    print("G7=OPEN")
    return 0 if accepted else 3


if __name__=="__main__":
    raise SystemExit(main())
