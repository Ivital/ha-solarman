#!/usr/bin/env python3
"""Read-only deployed tree audit; no credentials, database writes or restarts."""
import ast
import collections
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import urllib.parse

if len(sys.argv) != 3:
    raise SystemExit("Usage: audit_v103_3_installed_tree.py REFERENCE_TREE OPS_SCRIPT")
ref = Path(sys.argv[1]).resolve()
ops = Path(sys.argv[2]).read_text()
source = ref / "deploy/rakurs/standalone"
counts = collections.Counter()
issues = []
def emit(status, scope, name, detail=""):
    counts[scope, status] += 1
    print(f"{status} {scope} {name}" + (f" {detail}" if detail else ""), flush=True)
    if status in {"DIFFERENT","MISSING","ERROR","EXTRA_PUBLIC","UNSAFE","INACTIVE"}:
        issues.append((status,scope,name))
def run(argv, timeout=15):
    try:
        return subprocess.run(argv, cwd="/tmp", capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
def digest(data):
    return hashlib.sha256(data).hexdigest()
def blob(data):
    return hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()
def inside(path, root):
    return path.resolve().is_relative_to(root.resolve())
def compare(path, expected, root, scope, name):
    if not path.exists():
        emit("MISSING",scope,name)
        return False
    if not inside(path,root) or not path.is_file():
        emit("UNSAFE",scope,name,"not a regular in-tree file")
        return False
    try:
        actual = path.read_bytes()
        target = expected if isinstance(expected,bytes) else expected.read_bytes()
    except OSError:
        emit("ERROR",scope,name,"read failed")
        return False
    if actual == target:
        emit("MATCH",scope,name, "sha256="+digest(actual))
        return True
    emit("DIFFERENT",scope,name,"actual_blob="+blob(actual)+" expected_blob="+blob(target)+" actual_sha256="+digest(actual)+" expected_sha256="+digest(target))
    return False

def inventory(root):
    """Do not follow directory symlinks or inspect generated caches."""
    if not root.is_dir():
        return []
    out=[]
    for current, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in {"__pycache__",".venv",".git","venv","node_modules"})
        for d in list(dirs):
            p=Path(current)/d
            if p.is_symlink():
                out.append(p)
                dirs.remove(d)
        out.extend(Path(current)/n for n in sorted(names) if not n.endswith((".pyc",".pyo")))
    return sorted(out)

def listed(path):
    return {x.strip() for x in path.read_text().splitlines() if x.strip() and not x.lstrip().startswith("#")}

expected = {str(p.relative_to(source)): p for p in inventory(source)}
runtime = {
    "WEB": Path("/opt/rakurs/standalone"),
    "POLLER": Path("/opt/rakurs-poller/standalone"),
    "DECODER": Path("/opt/rakurs-decoder/standalone"),
}
required_web = listed(source/"parallel_release_manifest.txt") | listed(source/"release_manifest.txt")
required_web |= {"history_cache.py","history_materialized.py","common_power_history.py",
                 "energy_common_window.py","energy_integral_audit.py","energy_period_rollup.py",
                 "paired_capture.py","paired_history.py","paired_snapshot.py","temporal_alignment.py"}
required = {
    "WEB": required_web,
    "POLLER": {"__init__.py","poll_worker.py","full_register_scan.py","candidate_capture.py","modbus_wire.py","mysql_transport.py","config_api.py"},
    "DECODER": {"__init__.py","decoder_worker.py","verified_decode.py","register_decoder.py","mysql_transport.py"},
}
print("=== ALL INSTALLED APPLICATION FILES ===")
for scope,root in runtime.items():
    print("ROOT",scope,root)
    actual = inventory(root)
    seen=set()
    for p in actual:
        name=str(p.relative_to(root))
        seen.add(name)
        if name in expected:
            compare(p,expected[name],root,scope,name)
        else:
            emit("UNTRACKED",scope,name,"metadata only")
        if not inside(p,root) or not p.is_file():
            emit("UNSAFE",scope,name,"symlink or non-file outside runtime")
            continue
        # Parse only source code, never execute or import installed modules.
        if p.suffix==".py":
            try:
                tree=ast.parse(p.read_bytes(),filename=str(p))
                counts[scope,"PY_SYNTAX_PASS"]+=1
                for node in ast.walk(tree):
                    if isinstance(node,ast.ImportFrom) and node.level==1 and node.module:
                        mod=node.module.split(".")[0]
                        if mod+".py" in expected and not (root/(mod+".py")).is_file() and not (root/mod/"__init__.py").is_file():
                            emit("IMPORT_REVIEW",scope,name,"relative_module="+mod)
            except (SyntaxError,ValueError,OSError):
                emit("ERROR",scope,name,"Python parse failed")
        elif p.suffix==".js":
            # node --check performs syntax validation without executing code.
            result=run(["/usr/bin/node","--check",str(p)])
            if result is not None and result.returncode==0:
                counts[scope,"JS_SYNTAX_PASS"]+=1
            else:
                emit("ERROR",scope,name,"JavaScript syntax check failed")
        if name in expected and p.is_file():
            st=p.stat()
            if st.st_mode & 0o022:
                emit("PERMISSION_REVIEW",scope,name,"group/world writable")
    for name in sorted(required[scope]-seen):
        emit("MISSING",scope,name,"manifest/entrypoint requirement")
    # Not every repository script is a deployed runtime component.
    print("REPOSITORY_ONLY_COUNT",scope,len(set(expected)-seen))

print("=== ROOT LEVEL CODE AND CATALOGS ===")
for scope,root in runtime.items():
    parent=root.parent
    if not parent.is_dir():
        emit("MISSING",scope,str(parent))
        continue
    for p in sorted(parent.iterdir()):
        if p.name in {"standalone",".venv","__pycache__"}:
            continue
        if p.name in {"signal_catalog.json","modbus_full_catalog.json"}:
            compare(p,ref/"deploy/rakurs"/p.name,parent,scope+"-ROOT",p.name)
        elif p.name in expected and p.is_file():
            compare(p,expected[p.name],parent,scope+"-ROOT",p.name)
        else:
            emit("ROOT_REVIEW",scope,p.name,"metadata only")
for p in sorted(Path("/opt").glob("rakurs*")):
    if p not in {x.parent for x in runtime.values()}:
        emit("ROOT_REVIEW","OPT",p.name,"metadata only")

print("=== PUBLIC STATIC MIRROR AND HTTPS ===")
public=Path("/var/www/rakurs-static")
static_expected={k[7:]:v for k,v in expected.items() if k.startswith("static/")}
seen=set()
for p in inventory(public):
    name=str(p.relative_to(public))
    seen.add(name)
    if name in static_expected:
        compare(p,static_expected[name],public,"PUBLIC",name)
    else:
        emit("EXTRA_PUBLIC","PUBLIC",name,"untracked exposed path; contents not read")
for name in sorted(set(static_expected)-seen):
    emit("MISSING","PUBLIC",name,"repository static asset")
domain="rakurs.zakryttya.org.ua"
for name,p in sorted(static_expected.items()):
    url="https://"+domain+"/static/"+urllib.parse.quote(name,safe="/")
    r=run(["curl","--noproxy","*","--resolve",domain+":443:127.0.0.1",
           "--connect-timeout","2","--max-time","5","-fsS",url],timeout=6)
    if r is None or r.returncode:
        emit("ERROR","HTTPS",name,"asset unavailable")
    elif r.stdout==p.read_bytes():
        emit("MATCH","HTTPS",name,"sha256="+digest(r.stdout))
    else:
        emit("DIFFERENT","HTTPS",name,"actual_sha256="+digest(r.stdout)+" expected_sha256="+digest(p.read_bytes()))
for name in ("app.js","app-stable-20261124.js"):
    web_alias=runtime["WEB"]/"static"/name
    try:
        good=web_alias.is_symlink() and os.readlink(web_alias)=="app-parallel-twin-20261125.js" and (public/name).samefile(public/"app-parallel-twin-20261125.js")
    except OSError:
        good=False
    emit("MATCH" if good else "DIFFERENT","ALIASES",name)

print("=== SYSTEMD UNITS AND DROP-INS ===")
# Include the exact units generated by the successfully executed ops script.
generated={}
for pattern,name in [
    (r'cat > "\$WORK/\$BUILDER" <<.UNITFILE.\n(.*?)\nUNITFILE', "rakurs-history-cache.service"),
    (r'cat > "\$WORK/\$TIMER" <<.UNITFILE.\n(.*?)\nUNITFILE', "rakurs-history-cache.timer"),
    (r'cat > "\$WORK/history.conf" <<.UNITFILE.\n(.*?)\nUNITFILE', "90-history-cache.conf"),
]:
    m=re.search(pattern,ops,re.S)
    if not m:
        emit("ERROR","SYSTEMD_REFERENCE",name,"ops template not found")
    else:
        generated[name]=(m.group(1)+"\n").encode()
unit_sources=collections.defaultdict(list)
for name,p in expected.items():
    if p.suffix in {".service",".timer",".conf"} and not name.startswith("static/"):
        unit_sources[p.name].append(p)
units=set(x for x in unit_sources if x.endswith((".service",".timer")))
units.update(["rakurs-history-cache.service","rakurs-history-cache.timer"])
r=run(["systemctl","list-unit-files","--no-legend","--no-pager","rakurs*"])
if r and r.returncode==0:
    units.update(l.split()[0] for l in r.stdout.decode().splitlines() if l.split() and l.split()[0].endswith((".service",".timer")))
for unit in sorted(units):
    r=run(["systemctl","show",unit,"-p","LoadState","-p","ActiveState","-p","SubState","-p","UnitFileState","-p","FragmentPath","-p","DropInPaths","-p","User","-p","WorkingDirectory","-p","MainPID","-p","Result","-p","ExecMainStatus","-p","NRestarts","-p","ProtectSystem","-p","NoNewPrivileges"])
    if not r or r.returncode:
        emit("UNIT_REVIEW","SYSTEMD",unit,"not resolved")
        continue
    props=dict(l.split("=",1) for l in r.stdout.decode(errors="replace").splitlines() if "=" in l)
    print("UNIT",unit," ".join(k+"="+props.get(k,"") for k in ("LoadState","ActiveState","SubState","UnitFileState","User","WorkingDirectory","MainPID","Result","ExecMainStatus","NRestarts","ProtectSystem","NoNewPrivileges")))
    if unit in {"rakurs-standalone.service","rakurs-poller.service","rakurs-decoder.service","rakurs-history-cache.timer"} and props.get("ActiveState")!="active":
        emit("INACTIVE","SYSTEMD",unit)
    paths=([props["FragmentPath"]] if props.get("FragmentPath") else [])+props.get("DropInPaths","").split()
    for raw in paths:
        p=Path(raw)
        # Do not print unit content or hash unknown site-specific drop-ins.
        if p.name in generated:
            compare(p,generated[p.name],Path("/etc/systemd"),"SYSTEMD",unit+"/"+p.name)
        elif p.name in unit_sources and len(unit_sources[p.name])==1:
            compare(p,unit_sources[p.name][0],Path("/etc/systemd"),"SYSTEMD",unit+"/"+p.name)
        else:
            emit("LOCAL_CONFIG_REVIEW","SYSTEMD",unit+"/"+p.name,"contents withheld")
print("=== NGINX CONFIGURATION AND HTTP PROTECTION ===")
r=run(["nginx","-t"],timeout=10)
emit("MATCH" if r and r.returncode==0 else "ERROR","NGINX","syntax")
r=run(["nginx","-T"],timeout=15)
if r and r.returncode==0:
    # nginx -T can include unrelated sites; never print its raw output.
    blocks=re.split(r"(?m)^# configuration file (.+):\s*$",r.stdout.decode(errors="replace"))
    for i in range(1,len(blocks)-1,2):
        name,body=blocks[i],blocks[i+1]
        if re.search(r"(?m)^\s*server_name\s+[^;]*\brakurs\.zakryttya\.org\.ua\b",body):
            p=Path(name)
            if p.is_file() and inside(p,Path("/etc/nginx")):
                candidates=[q for q in expected.values() if q.name.startswith("nginx-") and q.suffix==".conf"]
                matches=[q.name for q in candidates if q.read_bytes()==p.read_bytes()]
                emit("MATCH" if matches else "LOCAL_CONFIG_REVIEW","NGINX",str(p),"reference="+(",".join(matches) if matches else "no exact repository template"))
else:
    emit("ERROR","NGINX","effective config inspection")
for route,want in [("/login","200"),("/api/v1/status","401"),("/api/v1/parallel","401"),("/api/v1/history/range","401")]:
    r=run(["curl","--noproxy","*","--resolve",domain+":443:127.0.0.1","--max-time","5","-sS","-o","/dev/null","-w","%{http_code}","https://"+domain+route],timeout=6)
    code=r.stdout.decode() if r and r.returncode==0 else "ERROR"
    emit("MATCH" if code==want else "ERROR","HTTP",route,"status="+code+" expected="+want)
print("=== CONFIG FILE METADATA (NO CONTENT) ===")
for name in ("rakurs","rakurs-poller","rakurs-decoder"):
    p=Path("/etc")/name
    for q in sorted(p.iterdir()) if p.is_dir() else []:
        st=q.lstat()
        print("CONFIG",name+"/"+q.name,"mode="+oct(stat.S_IMODE(st.st_mode)),"uid="+str(st.st_uid),"gid="+str(st.st_gid))
print("=== CACHE STATE (READ ONLY) ===")
import sqlite3
cache=Path("/var/cache/rakurs-history/history.sqlite3")
try:
    con=sqlite3.connect(cache.as_uri()+"?mode=ro",uri=True,timeout=2)
    try:
        row=con.execute("SELECT COUNT(*),MIN(tick),MAX(tick),MIN(refreshed),MAX(refreshed) FROM cache_bucket").fetchone()
        print("CACHE_BUCKETS",row)
        print("CACHE_QUICK_CHECK",con.execute("PRAGMA quick_check(1)").fetchone()[0])
    finally:
        con.close()
except sqlite3.Error:
    emit("ERROR","CACHE","read-only inspection failed")
print("=== SUMMARY ===")
for (scope,status),n in sorted(counts.items()):
    print("COUNT",scope,status,n)
print("REVIEW_REQUIRED",len(issues))
print("AUDIT_COMPLETED=YES")
print("DEPLOYMENT_CHANGES=0 MYSQL_WRITES=0 SERVICES_RESTARTED=0")
sys.exit(0 if not issues else 3)
