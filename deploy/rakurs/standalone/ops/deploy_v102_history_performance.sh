#!/usr/bin/env bash
# V102: real data equivalence and performance gate, web-only rollback.
set -Eeuo pipefail
umask 077
MODE=${1:---check}
case "$MODE" in --check|--apply) ;; *) echo 'Usage: --check or --apply' >&2; exit 2;; esac
cd /home/ivital/deye-monitoring-src
BASE=8153a67d0bde3ed02e4fb154589662663b5afba5
EXPECTED=ab337a57761c4a88b18685f469146c9c6e2268ba
BRANCH=feature/rakurs-v100-acquisition
REPORT="$HOME/RAKURS-V102-DEPLOY-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
sudo -v
git fetch origin "$BRANCH"
test "$(git rev-parse FETCH_HEAD)" = "$EXPECTED"
git merge-base --is-ancestor "$BASE" "$EXPECTED"
sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- "$PWD" "$(id -un)" "$BASE" "$EXPECTED" "$MODE" <<'ROOT'
set -Eeuo pipefail
umask 077
REPO=$1
OPERATOR=$2
BASE=$3
EXPECTED=$4
MODE=$5
PREFIX=deploy/rakurs/standalone
WEB=/opt/rakurs/standalone
PUBLIC=/var/www/rakurs-static
UNIT=rakurs-standalone.service
DOMAIN=rakurs.zakryttya.org.ua
ASSETS=(rakurs-v7-model.js rakurs-v7.js rakurs-chart.js rakurs-product-charts.js app-parallel-twin-20261125.js app.js app-stable-20261124.js)
PRIMARY=(rakurs-v7-model.js rakurs-v7.js rakurs-chart.js rakurs-product-charts.js app-parallel-twin-20261125.js)
BACKEND=(common_power_history.py energy_common_window.py templates/index.html)
WORK=$(mktemp -d /tmp/rakurs-v102-work.XXXXXXXX)
TESTROOT=$(runuser -u rakurs -- mktemp -d /tmp/rakurs-v102.XXXXXXXX)
CANDIDATE="$TESTROOT/deploy/rakurs"
ARMED=0
BACKUP=
pid() { systemctl show "$1" -p MainPID --value; }
ready() {
    local code
    for i in {1..12}; do
        code=$(curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 5 -sS -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/status" || true)
        if [[ "$code" == 401 ]] && systemctl is-active --quiet "$UNIT"; then
            echo 'PROTECTED_HTTP=401'
            return 0
        fi
        sleep 1
    done
    return 1
}
verify_http() {
    local source=$1 dest=${2:-} f
    for f in "${ASSETS[@]}"; do
        curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 8 -fsS "https://$DOMAIN/static/$f" -o "$WORK/http.tmp" || return 1
        cmp "$WORK/http.tmp" "$source/static/$f" || return 1
        if [[ -n "$dest" ]]; then
            runuser -u rakurs -- tee "$dest/$f" < "$WORK/http.tmp" >/dev/null || return 1
        fi
        echo "HTTPS_MATCH=$f"
    done
}
restore() {
    local f
    systemctl stop "$UNIT" || return 1
    for f in "${ASSETS[@]}"; do
        rm -f "$WEB/static/$f" "$PUBLIC/$f" || return 1
    done
    cp -a "$BACKUP/web/static/." "$WEB/static/" || return 1
    cp -a "$BACKUP/public/." "$PUBLIC/" || return 1
    for f in "${BACKEND[@]}"; do
        cp -a "$BACKUP/web/$f" "$WEB/$f" || return 1
        cmp "$WORK/base/$f" "$WEB/$f" || return 1
    done
    systemctl start "$UNIT" || return 1
    ready || return 1
    verify_http "$WORK/base" || return 1
}
onexit() {
    local rc=$?
    trap - EXIT ERR INT TERM
    set +e
    if [[ "$ARMED" == 1 ]]; then
        echo '=== ROLLBACK ==='
        if restore; then echo 'ROLLBACK=PASS'; else echo "ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        ((rc != 0)) || rc=1
    fi
    rm -rf -- "$WORK" "$TESTROOT"
    exit "$rc"
}
trap onexit EXIT
trap 'echo "ERROR_LINE=$LINENO"' ERR
trap 'exit 130' INT
trap 'exit 143' TERM
git_as_user() { runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
git_as_user archive "$EXPECTED" | runuser -u rakurs -- tar -xf - -C "$TESTROOT"
FILES=("${BACKEND[@]}")
for f in "${ASSETS[@]}"; do FILES+=("static/$f"); done
for f in "${FILES[@]}"; do
    mkdir -p "$WORK/base/$(dirname "$f")" "$WORK/new/$(dirname "$f")"
    git_as_user show "$BASE:$PREFIX/$f" > "$WORK/base/$f"
    git_as_user show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
done
echo '=== ACTIVE RELEASE INTEGRITY ==='
# Baseline modules are read only; never installed into the active application.
for f in energy_common_window common_power_history; do
    git_as_user show "$BASE:$PREFIX/$f.py" | runuser -u rakurs -- tee "$TESTROOT/$f.baseline.py" >/dev/null
done
for s in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service; do systemctl is-active "$s"; done
POLL_PID=$(pid rakurs-poller.service)
DECODER_PID=$(pid rakurs-decoder.service)
NGINX_PID=$(pid nginx.service)
for f in "${FILES[@]}"; do cmp "$WORK/base/$f" "$WEB/$f"; done
for f in "${ASSETS[@]}"; do cmp "$WORK/base/static/$f" "$PUBLIC/$f"; done
test "$(stat -c %a "$WEB/static")" = 750
test "$(stat -c %a "$PUBLIC")" = 755
for f in app.js app-stable-20261124.js; do
    test -L "$WEB/static/$f"
    test "$(readlink "$WEB/static/$f")" = app-parallel-twin-20261125.js
    test "$PUBLIC/$f" -ef "$PUBLIC/app-parallel-twin-20261125.js"
done
ready
verify_http "$WORK/base"
echo '=== REGRESSION TESTS ==='
(
    cd "$TESTROOT"
    runuser -u rakurs -- /var/lib/rakurs/.venv/bin/python -B tests/test_rakurs_v101_aligned_history.py
    runuser -u rakurs -- node --test tests/test_rakurs_common_overview_history.js
)
cat > "$TESTROOT/audit.py" <<'PY'
from datetime import timedelta, timezone
from time import monotonic
import json, sys
from standalone import app as a
from standalone import common_power_history as common
from standalone import paired_history as paired

duration, method, mode = int(sys.argv[1]), sys.argv[2], sys.argv[3]
offset = int(sys.argv[4])
benchmark = mode == 'compare'
record = {}
if benchmark:
    from pathlib import Path
    import importlib.util
    def module(name, filename):
        spec=importlib.util.spec_from_file_location('standalone.'+name, Path(__file__).with_name(filename))
        m=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    old_energy=module('_v101_energy','energy_common_window.baseline.py')
    old_common=module('_v101_common','common_power_history.baseline.py')
    old_common.estimate_window=old_energy.estimate_window
    new_build=common.build_history
    def measured(*args,**kwargs):
        t=monotonic()
        result=new_build(*args,**kwargs)
        elapsed=monotonic()-t
        # load_history enriches the returned dictionary in place after this
        # call. Compare a detached snapshot of the actual build output only.
        from copy import deepcopy
        record.update(args=args,kwargs=kwargs,result=deepcopy(result),new=elapsed)
        return result
    common.build_history=measured
def iso(t):
    return t.replace(tzinfo=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")

original = common.query_common_points
def traced(query,binding,lo,hi,now):
    t=monotonic()
    print("READ_STREAM",binding.get("device_id"),binding.get("field_key"),binding.get("unit"),file=sys.stderr,flush=True)
    result=original(query,binding,lo,hi,now)
    print("STREAM_OK",len(result),round(monotonic()-t,3),file=sys.stderr,flush=True)
    return result
common.query_common_points=traced
with a.app.app_context():
    db=a.open_db()
    try:
        with db.cursor() as c:
            c.execute("START TRANSACTION READ ONLY")
            c.execute("SELECT UTC_TIMESTAMP(6) AS t")
            now=c.fetchone()["t"]
    finally:
        db.rollback()
        db.close()
    end=(now-timedelta(seconds=25+offset)).replace(microsecond=0)
    start=end-timedelta(seconds=duration)
    t=monotonic()
    if mode=="api":
        with a.app.test_request_context("/api/v1/history/range",query_string={
            "net":"1","key":"load_power","method":method,"start":iso(start),"end":iso(end)}):
            response=a.history_range()
            assert response.status_code==200
            report=response.get_json()
    else:
        devices=a.parallel_registered_devices()
        if method=="paired-v1":
            report=paired.load_history(a.open_db,devices,start,end)
            scope="physical_paired_history"
        else:
            report=common.load_history(a.open_db,devices,start,end,aligned=True)
            scope="common_eight_stream_history"
        report={"data_source":"mysql","signal_key":"load_power","scope":scope,**report}
    assert report["state"]==("available" if method=="paired-v1" else "estimated"),report.get("reason")
    print("ARCHIVE_READ_SECONDS",round(monotonic()-t,3),file=sys.stderr,flush=True)
    if benchmark:
        t=monotonic()
        old=old_common.build_history(*record["args"],**record["kwargs"])
        elapsed=monotonic()-t
        print("CPU_SECONDS_OLD",round(elapsed,3),"CPU_SECONDS_NEW",round(record["new"],3),file=sys.stderr,flush=True)
        if old != record["result"]:
            def differences(a,b,path="report"):
                if a==b: return
                if isinstance(a,dict) and isinstance(b,dict):
                    if a.keys()!=b.keys():
                        yield path+".keys",repr(sorted(a.keys()-b.keys())),repr(sorted(b.keys()-a.keys()))
                    for k in a.keys() & b.keys():
                        yield from differences(a[k],b[k],path+"."+str(k))
                elif isinstance(a,list) and isinstance(b,list) and len(a)==len(b):
                    for i,(x,y) in enumerate(zip(a,b)):
                        yield from differences(x,y,path+"["+str(i)+"]")
                else:
                    yield path,repr(a),repr(b)
            from itertools import islice
            for path,a,b in islice(differences(old,record["result"]),20):
                print("EQUIVALENCE_DIFF",path,a,b,file=sys.stderr,flush=True)
            raise AssertionError("V102 changed numerical results, coverage or interval coordinates")
        print("EXACT_V101_EQUIVALENCE=PASS",file=sys.stderr,flush=True)
        assert record["new"]<elapsed,"No measured calculation speedup"
    print(json.dumps(a.serialize({"start":iso(start),"end":iso(end),"method":method,"report":report})))
PY
cat > "$TESTROOT/audit.js" <<'JS'
const assert=require("node:assert/strict");
const fs=require("node:fs");
const M=require(process.argv[2]);
const r=JSON.parse(fs.readFileSync(0,"utf8"));
(async()=>{
    const start=Date.parse(r.start),end=Date.parse(r.end);
    let all;
    if(r.method==="paired-v1"){
        const p=await M.loadPairedHistory(async()=>r.report,start,end);
        assert(p.complete>=20);
        assert(p.complete/(p.complete+p.excluded)>=0.8);
        all=p.series;
    }else{
        all=await M.loadAlignedHistory(async()=>r.report,start,end);
        assert.equal(all.pv1.length,(end-start)/300000);
    }
    const keys=["pv1","pv2","pv","load","battery","grid","soc","soc-other"];
    const axis=all.pv1.map(p=>p.timestamp),counts={};
    for(const k of keys){
        assert.deepEqual(all[k].map(p=>p.timestamp),axis);
        counts[k]=all[k].filter(p=>Number.isFinite(p.number)).length;
        assert(counts[k]>0,"Missing channel: "+k);
    }
    assert.equal(new Set(axis).size,axis.length);
    assert(axis.every((t,i)=>i===0||t>axis[i-1]));
    const complete=axis.filter((_,i)=>keys.every(k=>Number.isFinite(all[k][i].number))).length;
    console.log(JSON.stringify({method:r.method,seconds:(end-start)/1000,axis_points:axis.length,
        complete_all_eight:complete,missing_any:axis.length-complete,
        coverage_pct:+(100*complete/axis.length).toFixed(2),valid_by_channel:counts,
        shared_axis:"PASS",duplicate_timestamps:0}));
    assert(complete>0);
    if(end-start===3600000)assert(complete>=Math.ceil(axis.length*0.8),"Insufficient hourly coverage");
})().catch(e=>{console.error(e);process.exitCode=1});
JS
chown rakurs:rakurs "$TESTROOT/audit.py" "$TESTROOT/audit.js"
audit() {
    local importroot=$1 static=$2 seconds=$3 method=$4 mode=$5 offset=${6:-0} json
    json=$(mktemp "$WORK/audit.XXXXXXXX")
    echo "=== ARCHIVE $seconds $method $mode ==="
    (
        cd "$TESTROOT"
        runuser -u rakurs -- env PYTHONPATH="$importroot" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 20s /var/lib/rakurs/.venv/bin/python -B -P "$TESTROOT/audit.py" "$seconds" "$method" "$mode" "$offset" > "$json"
        runuser -u rakurs -- timeout 12s node "$TESTROOT/audit.js" "$static/rakurs-v7-model.js" < "$json"
    )
}
echo '=== REAL ARCHIVE PREFLIGHT ==='
audit "$CANDIDATE" "$CANDIDATE/standalone/static" 600 paired-v1 direct
audit "$CANDIDATE" "$CANDIDATE/standalone/static" 3600 aligned-v1 direct
audit "$CANDIDATE" "$CANDIDATE/standalone/static" 86400 aligned-v1 compare
echo '=== TWO CONCURRENT REAL ARCHIVE READS ==='
audit "$CANDIDATE" "$CANDIDATE/standalone/static" 86400 aligned-v1 direct 0 &
P1=$!
audit "$CANDIDATE" "$CANDIDATE/standalone/static" 86400 aligned-v1 direct 300 &
P2=$!
RC=0
wait "$P1" || RC=1
wait "$P2" || RC=1
test "$RC" = 0
echo 'CONCURRENT_ARCHIVE_READS=PASS'
if [[ "$MODE" == --check ]]; then
    echo 'RAKURS_V102_PERFORMANCE_PREFLIGHT=PASS'
    echo 'DEPLOYMENT_CHANGES=0'
    exit 0
fi
echo '=== BACKUP ==='
BACKUP=$(mktemp -d /var/backups/rakurs-v102-XXXXXXXX)
mkdir -p "$BACKUP/web/static" "$BACKUP/web/templates" "$BACKUP/public"
W=(); P=()
for f in "${ASSETS[@]}"; do W+=("$WEB/static/$f"); P+=("$PUBLIC/$f"); done
cp -a -- "${W[@]}" "$BACKUP/web/static/"
cp -a -- "${P[@]}" "$BACKUP/public/"
for f in "${BACKEND[@]}"; do
    cp -a "$WEB/$f" "$BACKUP/web/$f"
    cmp "$WORK/base/$f" "$BACKUP/web/$f"
done
for f in "${ASSETS[@]}"; do
    cmp "$WORK/base/static/$f" "$BACKUP/web/static/$f"
    cmp "$WORK/base/static/$f" "$BACKUP/public/$f"
done
echo "BACKUP=$BACKUP"
replace() {
    local src=$1 dst=$2 tmp
    test -f "$dst"
    test ! -L "$dst"
    tmp=$(mktemp "$(dirname "$dst")/.v102.XXXXXXXX")
    install -o "$(stat -c %u "$dst")" -g "$(stat -c %g "$dst")" -m "$(stat -c %a "$dst")" "$src" "$tmp"
    mv -fT "$tmp" "$dst"
}
ARMED=1
echo '=== INSTALL WEB ONLY ==='
systemctl stop "$UNIT"
for f in "${BACKEND[@]}"; do replace "$WORK/new/$f" "$WEB/$f"; done
f=rakurs-v7-model.js
replace "$WORK/new/static/$f" "$WEB/static/$f"
replace "$WORK/new/static/$f" "$PUBLIC/$f"
for f in "${FILES[@]}"; do cmp "$WORK/new/$f" "$WEB/$f"; done
for f in "${ASSETS[@]}"; do cmp "$WORK/new/static/$f" "$PUBLIC/$f"; done
systemctl start "$UNIT"
ready
echo '=== LIVE HTTPS AND ARCHIVE API ==='
DELIVERED=$(runuser -u rakurs -- mktemp -d "$TESTROOT/delivered.XXXXXXXX")
verify_http "$WORK/new" "$DELIVERED"
audit /opt/rakurs "$DELIVERED" 600 paired-v1 api
audit /opt/rakurs "$DELIVERED" 3600 aligned-v1 api
audit /opt/rakurs "$DELIVERED" 86400 aligned-v1 api
for s in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service; do systemctl is-active "$s"; done
test "$(pid rakurs-poller.service)" = "$POLL_PID"
test "$(pid rakurs-decoder.service)" = "$DECODER_PID"
test "$(pid nginx.service)" = "$NGINX_PID"
ARMED=0
echo 'POLLER_RESTARTED=NO'
echo 'DECODER_RESTARTED=NO'
echo 'NGINX_RESTARTED=NO'
echo 'DATABASE_SCHEMA_CHANGES=0'
echo 'CSS_CHANGES=0'
echo "RELEASE_ACCEPTED_SHA=$EXPECTED"
echo 'RAKURS_V102_PERFORMANCE_DEPLOY=PASS'
echo "RECOVERY_DIRECTORY=$BACKUP"
ROOT
echo "REPORT=$REPORT"
