#!/usr/bin/env bash
# Replace only the isolated rollup source tree. Keep packages, credentials and backups.
set -Eeuo pipefail
umask 077
REF=$1
MODE=$2
[[ "$MODE" == --check || "$MODE" == --apply ]]
SRC="$REF/deploy/rakurs/standalone"
LIVE=/opt/rakurs-rollup/deploy/rakurs/standalone
PARENT=$(dirname "$LIVE")
TIMER=rakurs-rollup.timer
UNIT=rakurs-rollup.service
EXCHANGE="$SRC/release_exchange.py"
test -d "$LIVE" && test ! -L "$LIVE"
systemctl is-active --quiet "$TIMER"
STAGE=$(mktemp -d "$PARENT/.rakurs-v103-3-rollup.XXXXXXXX")
OLD_ID=
NEW_ID=
STOPPED=0
COMMITTED=0
cleanup(){
    rc=$?
    trap - EXIT
    set +e
    if ((STOPPED)); then
        if (( ! COMMITTED )) && [[ -n "$NEW_ID" && "$(python3 -I -B "$EXCHANGE" identity "$LIVE" 2>/dev/null)" == "$NEW_ID" ]]; then
            if python3 -I -B "$EXCHANGE" exchange "$LIVE" "$STAGE" "$NEW_ID" "$OLD_ID"; then
                echo ROLLUP_ROLLBACK=PASS
            else
                echo "ROLLUP_ROLLBACK=FAIL RECOVERY=$STAGE"
                rc=1
            fi
        fi
        systemctl start "$TIMER" || rc=1
    fi
    # Never delete a recovery tree after a swap.
    if [[ -z "$OLD_ID" || "$(python3 -I -B "$EXCHANGE" identity "$STAGE" 2>/dev/null)" != "$OLD_ID" ]]; then
        if [[ -n "$STAGE" && -d "$STAGE" ]]; then rm -rf -- "$STAGE"; fi
    else
        echo "ROLLUP_RECOVERY_DIRECTORY=$STAGE"
    fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
/usr/bin/python3 -I -B - "$SRC" "$LIVE" "$STAGE" <<'PY'
import ast,hashlib,os,shutil,stat,sys
from pathlib import Path
src,live,stage=map(Path,sys.argv[1:])
old={
"app.py":"340d8dd055e4839c69779ea3ce12f2ceadec35a80f63ad048a1e83dadffa0686",
"candidate_capture.py":"4410f450c02511714d6967cb1db3d63a0fc333aa59ff400b9597eadd274e879a",
"common_power_history.py":"685b3a88aa04ba6d1061b7eeb33db58d0cee55e34e61dbc70a51f2470f8b945c",
"decoder_worker.py":"44d865e34b8fb5373def17805451d57ff852d357da6e9be757f8103e26c225d9",
"full_register_scan.py":"63e4672a65a75993b128972cd032401f9264dae26fd7953873227100c0b4b2eb",
"paired_capture.py":"9583b215ac1a72a266a548668d21d1a2219e05efeabe64341508709fc07d4c6d",
"paired_snapshot.py":"9bc2ac720295e4bad178bfba9a56953e035c986049f58e6208cc4a7e0d1bce03",
"poll_worker.py":"200b378b2e44156abf5a5fcf17b150ffff56fe0badb8348bc51737d6c9522c92",
"static/app-parallel-twin-20261125.js":"3b71556a841084778a45ded4d512bae5f29e2c15d484555c16195ea2c41a11be",
"static/app-stable-20261124.js":"3b71556a841084778a45ded4d512bae5f29e2c15d484555c16195ea2c41a11be",
"static/app.js":"3b71556a841084778a45ded4d512bae5f29e2c15d484555c16195ea2c41a11be",
"static/rakurs-chart.js":"331bc6e05f71d9b8e16abaacc9018d830b3c96f07b931c57d7425a3c919dca5a",
"static/rakurs-equipment-routes.js":"7afa45697def7a26b85b72d45d01d9b0aaf82de0722a86733c6a47736b2767ba",
"static/rakurs-parallel-routes.js":"c212cb52e177982fdd08362b2da8cfdb4090ef4d0f4b92f73a4ea664d73694ee",
"static/rakurs-product-charts.js":"9f98598d056dd99576bfea17232c5f8bc9a26107cb4b23310036f181461d3cde",
"static/rakurs-trend-routes.js":"2b3b291e392d25f49f1500f3a988e62e8fc297a8aa47bfcd08aecc7e6dd3c79a",
"static/rakurs-v7-model.js":"c2e2b042e6ed867796a8c273c942e20caffad7fdbfe99505a4cf423b667db644",
"static/rakurs-v7.js":"2a8602c579eb9c9332f9adb2fafc95a483fefae51ada9909b983ab4a9cb67f6c",
"templates/index.html":"d2da191b8b0892796a3c829a73525d78645918ae957373dd36fd779058a9b8c7",
"verified_decode.py":"e35b2e6bde88d5ba23237b230084da26e5f4d029dd38d84e5583de4c7389cc59",
}
def files(root):
    result={}
    for directory,dirs,names in os.walk(root,followlinks=False):
        dirs[:]=sorted(d for d in dirs if d not in {"__pycache__","ops"})
        for d in dirs:
            if (Path(directory)/d).is_symlink(): raise ValueError("Directory symlink: "+d)
        for n in names:
            if n.endswith((".pyc",".pyo")): continue
            p=Path(directory)/n
            if not p.is_file() or not p.resolve().is_relative_to(root.resolve()):
                raise ValueError("Unexpected path "+str(p))
            result[str(p.relative_to(root))]=p
    return result
a,b=files(live),files(src)
unknown=set(a)-set(b)
if unknown: raise ValueError("Unknown live files: "+str(sorted(unknown)))
changed=[]
for name,p in a.items():
    current=p.read_bytes()
    if current!=b[name].read_bytes():
        if hashlib.sha256(current).hexdigest()!=old.get(name):
            raise ValueError("Unapproved drift "+name)
        changed.append(name)
        print("ROLLUP_VERIFIED_OLD="+name)
def attrs(dst,st):
    os.chown(dst,st.st_uid,st.st_gid)
    os.chmod(dst,stat.S_IMODE(st.st_mode))
attrs(stage,live.stat())
for name,p in sorted(b.items()):
    dst=stage/name
    for parent in reversed(dst.parents):
        if parent==stage or not parent.is_relative_to(stage): continue
        if not parent.exists():
            parent.mkdir()
            prev=live/parent.relative_to(stage)
            attrs(parent,prev.stat() if prev.is_dir() else live.stat())
    shutil.copyfile(p,dst)
    attrs(dst,a[name].stat() if name in a else (live/"app.py").stat())
    if p.suffix==".py": ast.parse(dst.read_bytes(),filename=name)
    if dst.read_bytes()!=p.read_bytes(): raise ValueError("Stage mismatch "+name)
print("ROLLUP_STAGE_FILES="+str(len(b)))
print("ROLLUP_REPLACED="+str(len(changed)))
print("ROLLUP_ADDED="+str(len(set(b)-set(a))))
PY
(
    cd /tmp
    runuser -u rakurs-rollup -- env PYTHONPATH="$PARENT:$(dirname "$PARENT")/packages" PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -B -S - "$STAGE" <<'PY'
import sys,importlib.util
from pathlib import Path
p=Path(sys.argv[1])
spec=importlib.util.spec_from_file_location("standalone",p/"__init__.py",submodule_search_locations=[str(p)])
m=importlib.util.module_from_spec(spec)
sys.modules["standalone"]=m
spec.loader.exec_module(m)
from standalone import energy_rollup_refresh,energy_period_rollup,energy_rollup_store
print("ROLLUP_STAGED_IMPORTS=PASS")
PY
)
echo ROLLUP_PREFLIGHT=PASS
[[ "$MODE" == --apply ]] || exit 0
STOPPED=1
systemctl stop "$TIMER"
# Do not kill an in-flight rollup or interrupt a MySQL transaction.
test "$(systemctl show "$UNIT" -p ActiveState --value)" = inactive
OLD_ID=$(python3 -I -B "$EXCHANGE" identity "$LIVE")
NEW_ID=$(python3 -I -B "$EXCHANGE" identity "$STAGE")
python3 -I -B "$EXCHANGE" exchange "$LIVE" "$STAGE" "$OLD_ID" "$NEW_ID"
(
    cd /tmp
    runuser -u rakurs-rollup -- env PYTHONPATH="$PARENT:/opt/rakurs-rollup/packages" PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -B -S -c 'from standalone import energy_rollup_refresh,energy_period_rollup,energy_rollup_store; print("ROLLUP_INSTALLED_IMPORTS=PASS")'
)
python3 -I -B - "$SRC" "$LIVE" <<'PY'
import sys
from pathlib import Path
src,live=map(Path,sys.argv[1:])
a={str(p.relative_to(src)):p for p in src.rglob("*") if p.is_file() and "ops" not in p.relative_to(src).parts and "__pycache__" not in p.parts}
b={str(p.relative_to(live)):p for p in live.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
assert set(a)==set(b)
assert all(p.read_bytes()==b[k].read_bytes() for k,p in a.items())
print("ROLLUP_TREE_EXACT=PASS")
PY
systemctl start "$TIMER"
systemctl is-active --quiet "$TIMER"
COMMITTED=1
STOPPED=0
echo ROLLUP_RECONCILE=PASS
echo 'MYSQL_WRITES_BY_SCRIPT=0 POLLER_RESTARTED=NO DECODER_RESTARTED=NO WEB_RESTARTED=NO'
