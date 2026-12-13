#!/usr/bin/env python3
"""V166 #302: read-only frontend source, installed and loopback HTTPS inventory."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import quote
from time import monotonic

PREFIX="deploy/rakurs/standalone/"
DOMAIN="rakurs.zakryttya.org.ua"
WEB=Path("/opt/rakurs/standalone")
PUBLIC=Path("/var/www/rakurs-static")
ALIASES=("app.js","app-stable-20261124.js","app-parallel-twin-20261125.js")
UNITS=("rakurs-standalone.service","rakurs-poller.service","rakurs-decoder.service","nginx.service")


def run(args, timeout=15):
    return subprocess.run(args,check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout).stdout


def emit(kind, item):
    print(kind,json.dumps(item,ensure_ascii=False,sort_keys=True),flush=True)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def inventory(root):
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() or p.is_symlink()}


def safe_read(root, name):
    path=root/name
    if not path.resolve(strict=True).is_relative_to(root.resolve(strict=True)):
        raise ValueError("path outside approved root")
    if not path.is_file():
        raise ValueError("not a regular file")
    return path.read_bytes()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo",required=True)
    p.add_argument("--operator",required=True)
    p.add_argument("--sha",required=True)
    a=p.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}",a.sha):
        raise ValueError("Invalid release SHA")
    def git(*args):
        return run(["runuser","-u",a.operator,"--","git","-C",a.repo,*args])
    def services():
        return run(["systemctl","show",*UNITS,"-p","Id","-p","MainPID","-p","ActiveState","-p","ExecMainStartTimestampMonotonic"])
    if git("rev-parse","HEAD").decode().strip()!=a.sha or git("rev-parse","origin/main").decode().strip()!=a.sha:
        raise ValueError("Source revision mismatch")
    if git("branch","--show-current").decode().strip()!="main" or git("status","--porcelain"):
        raise ValueError("Source checkout not clean main")
    before=services()
    for unit in UNITS:
        if run(["systemctl","is-active",unit]).strip()!=b"active":
            raise ValueError("Inactive core service")
    layout=json.loads(git("show",a.sha+":"+PREFIX+"ops/runtime-layout.json"))
    public=set(layout["roles"]["public"]["files"])
    marker=layout["roles"]["public"]["private_marker"]
    entries={}
    for row in git("ls-tree","-r","-z",a.sha,"--",PREFIX+"static",PREFIX+"templates").split(b"\0"):
        if not row:
            continue
        meta,name=row.decode().split("\t",1)
        mode,kind,oid=meta.split(" ")
        if kind!="blob" or mode not in ("100644","100755"):
            raise ValueError("Unexpected repository frontend object "+name)
        rel=name.removeprefix(PREFIX)
        if not re.fullmatch(r"(static|templates)/[A-Za-z0-9_./-]+",rel) or ".." in Path(rel).parts:
            raise ValueError("Unexpected source path")
        entries[rel]=oid
    if not entries or len(entries)>300 or not public or len(public)>150:
        raise ValueError("Inventory outside approved bounds")
    if not {"templates/index.html","templates/login.html","static/app.js"}<=entries.keys():
        raise ValueError("Frontend inventory incomplete")
    deadline=monotonic()+180
    counts=Counter()
    issues=[]
    def record(layer,path,result,**details):
        counts[layer+"_"+result]+=1
        if result!="match":
            issues.append(dict(layer=layer,path=path,result=result))
        emit("FRONTEND_FILE",dict(layer=layer,path=path,result=result,**details))
    for rel,oid in sorted(entries.items()):
        if monotonic()>deadline:
            raise TimeoutError("Frontend inventory deadline")
        expected=digest(git("cat-file","blob",oid))
        try:
            actual=digest(safe_read(WEB,rel))
            record("web",rel,"match" if actual==expected else "mismatch",expected_sha256=expected,actual_sha256=actual)
        except (OSError,ValueError) as exc:
            record("web",rel,"unavailable",error=type(exc).__name__)
        if not rel.startswith("static/") or rel[7:] not in public:
            continue
        name=rel[7:]
        try:
            actual=digest(safe_read(PUBLIC,name))
            record("public",name,"match" if actual==expected else "mismatch",expected_sha256=expected,actual_sha256=actual)
        except (OSError,ValueError) as exc:
            record("public",name,"unavailable",error=type(exc).__name__)
        try:
            data=run(["curl","--noproxy","*","--resolve",DOMAIN+":443:127.0.0.1",
                      "--max-time","8","--fail","--silent","--show-error",
                      "--header","Accept-Encoding: identity",
                      "https://"+DOMAIN+"/static/"+quote(name,safe="/")],timeout=10)
            actual=digest(data)
            record("https",name,"match" if actual==expected else "mismatch",expected_sha256=expected,actual_sha256=actual)
        except (subprocess.SubprocessError,OSError) as exc:
            record("https",name,"unavailable",error=type(exc).__name__)
    missing_source=sorted(name for name in public if "static/"+name not in entries)
    web_extra=sorted({*("static/"+n for n in inventory(WEB/"static")),*("templates/"+n for n in inventory(WEB/"templates"))}-entries.keys())
    public_extra=sorted(inventory(PUBLIC)-public-{marker})
    private_static=sorted(rel[7:] for rel in entries if rel.startswith("static/") and rel[7:] not in public)
    alias_info={}
    for root,label in ((WEB/"static","web"),(PUBLIC,"public")):
        try:
            paths=[root/name for name in ALIASES]
            stats=[p.stat() for p in paths]
            alias_info[label]=dict(same_inode=len({(st.st_dev,st.st_ino) for st in stats})==1,
                                 symlinks=[p.is_symlink() for p in paths],
                                 same_bytes=len({digest(safe_read(root,n)) for n in ALIASES})==1)
        except (OSError,ValueError):
            alias_info[label]=dict(same_inode=False,same_bytes=False)
    unchanged=services()==before
    if git("rev-parse","HEAD").decode().strip()!=a.sha:
        unchanged=False
    passed=(not issues and not missing_source and not web_extra and not public_extra
            and all(x["same_bytes"] for x in alias_info.values())
            and alias_info["public"]["same_inode"] and unchanged)
    emit("FRONTEND_INVENTORY",dict(sha=a.sha,tracked=len(entries),expected_public=len(public),
         counts=dict(counts),missing_source=missing_source,web_extra=web_extra,public_extra=public_extra,
         tracked_static_outside_public_manifest=private_static,alias_info=alias_info,issues=issues,
         services_unchanged=unchanged,remote_browser_cache_verified=False,scope="frontend files and local HTTPS only"))
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("RAKURS_V166_FRONTEND_INTEGRITY="+("PASS" if passed else "REVIEW"))
    return 0 if passed else 3


if __name__=="__main__":
    raise SystemExit(main())
