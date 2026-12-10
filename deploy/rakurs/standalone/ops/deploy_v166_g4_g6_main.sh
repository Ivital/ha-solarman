#!/usr/bin/env bash
# V166 G4-G6 integrated deployment. Existing derived V2 table only; no raw, schema or collector changes.
set -Eeuo pipefail
umask 077
BASE=a636bd8cfe9b6244b54939e74f45bf3cb0b48c94
EXPECTED=${1:?Provide green main SHA}
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ ]]
cd /home/ivital/deye-monitoring-src
REPO=$PWD
PREFIX=deploy/rakurs/standalone
REPORT="$HOME/RAKURS-V166-G4-G6-DEPLOY-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
trap 'rc=$?; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
git fetch origin main
test "$(git rev-parse origin/main)" = "$EXPECTED"
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
git merge-base --is-ancestor "$BASE" "$EXPECTED"
# Reject unrelated runtime changes in this narrowly scoped release.
EXPECTED_DIFF=$(printf '%s\n' "$PREFIX"/{ops/deploy_v166_g4_g6_main.sh,app.py,site_history.py,site_history_materialized.py,site_rollup.py,site_rollup_store.py,templates/index.html,static/rakurs-v7.js,static/rakurs-v7-model.js,static/rakurs-trend-routes.js,static/app-parallel-twin-20261125.js,static/app.js,static/app-stable-20261124.js} | LC_ALL=C sort)
test "$(git diff --name-only "$BASE" "$EXPECTED" -- "$PREFIX" | LC_ALL=C sort)" = "$EXPECTED_DIFF"
case "$(git rev-parse HEAD)" in "$BASE"|"$EXPECTED") ;; *) echo UNEXPECTED_LOCAL_HEAD; exit 1;; esac
# Require the approved helper itself from the same main commit.
git show "$EXPECTED:$PREFIX/ops/deploy_v166_g4_g6_main.sh" >/dev/null
sudo -v
git merge --ff-only "$EXPECTED"
test "$(git rev-parse HEAD)" = "$EXPECTED"
sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- "$REPO" "$(id -un)" "$BASE" "$EXPECTED" <<'ROOT'
set -Eeuo pipefail
umask 077
REPO=$1 OPERATOR=$2 BASE=$3 EXPECTED=$4
WEB=/opt/rakurs/standalone
PUBLIC=/var/www/rakurs-static
PREFIX=deploy/rakurs/standalone
UNIT=rakurs-standalone.service
DOMAIN=rakurs.zakryttya.org.ua
WORK=$(mktemp -d /tmp/rakurs-g4-g6-deploy.XXXXXXXX)
BACKUP=
ARMED=0
OLD=(templates/index.html app.py site_history.py site_rollup.py site_rollup_store.py)
NEW=(site_history_materialized.py)
PRIMARY=(rakurs-v7-model.js rakurs-v7.js rakurs-trend-routes.js app-parallel-twin-20261125.js)
ALIASES=(app.js app-stable-20261124.js)
ROLLUP=/opt/rakurs-site-rollup/deploy/rakurs/standalone
ROLLUP_BASE=a4181d0e0024ecea21f901c78b31ae4aa340fefe
ROLLUP_OLD=(site_history.py site_rollup.py site_rollup_store.py energy_common_window.py)
ROLLUP_NEW=(site_history_materialized.py)
ROLLUP_UNIT=rakurs-site-rollup.service
ROLLUP_TIMER=rakurs-site-rollup.timer
ASSETS=("${PRIMARY[@]}" "${ALIASES[@]}")
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
identity(){ systemctl show rakurs-poller.service rakurs-decoder.service nginx.service -p Id -p MainPID -p ExecMainStartTimestampMonotonic; }
http_status(){ curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 5 -sS -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/status"; }
ready(){
    local code
    for i in {1..12}; do
        code=$(http_status || true)
        if [[ "$code" == "$HTTP_BASE" ]] && systemctl is-active --quiet "$UNIT"; then return 0; fi
        sleep 1
    done
    return 1
}
verify_http(){
    local root=$1 f
    for f in "${ASSETS[@]}"; do
        curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 8 -fsS "https://$DOMAIN/static/$f" -o "$WORK/http.tmp" || return 1
        cmp "$WORK/http.tmp" "$root/static/$f" || return 1
        echo "HTTPS_MATCH=$f"
    done
}
restore(){
    systemctl stop "$ROLLUP_TIMER" "$ROLLUP_UNIT" "$UNIT" || return 1
    local f
    for f in "${ROLLUP_OLD[@]}" "${ROLLUP_NEW[@]}"; do rm -f "$ROLLUP/$f" || return 1; done
    for f in "${OLD[@]}" "${NEW[@]}"; do rm -f "$WEB/$f" || return 1; done
    for f in "${ASSETS[@]}"; do rm -f "$WEB/static/$f" "$PUBLIC/$f" || return 1; done
    tar -xpf "$BACKUP/files.tar" -C / || return 1
    systemctl start "$UNIT" || return 1
    ready && verify_http "$WORK/base" || return 1
    systemctl start "$ROLLUP_TIMER" || return 1
    echo DERIVED_V2_ROWS_IF_COMMITTED=PRESERVED
}
finish(){
    local rc=$?
    trap - EXIT ERR INT TERM
    set +e
    if [[ "$ARMED" == 1 ]]; then
        if restore; then echo ROLLBACK=PASS; else echo "ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        ((rc!=0)) || rc=1
    fi
    rm -rf -- "$WORK"
    exit "$rc"
}
trap finish EXIT
trap 'echo "ERROR_LINE=$LINENO"' ERR
trap 'exit 130' INT
trap 'exit 143' TERM
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
test "$(gituser branch --show-current)" = main
mkdir -p "$WORK/base" "$WORK/new" "$WORK/worker-base" "$WORK/worker-new"
for f in "${ROLLUP_OLD[@]}"; do
    gituser show "$ROLLUP_BASE:$PREFIX/$f" > "$WORK/worker-base/$f"
    cmp "$WORK/worker-base/$f" "$ROLLUP/$f"
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/worker-new/$f"
done
for f in "${ROLLUP_NEW[@]}"; do
    test ! -e "$ROLLUP/$f" && test ! -L "$ROLLUP/$f"
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/worker-new/$f"
done
# Validate actual worker entrypoint and unchanged dependency baseline.
test "$(systemctl show "$ROLLUP_UNIT" -p WorkingDirectory --value)" = /opt/rakurs-site-rollup
for f in energy_integral_audit.py energy_period_rollup.py paired_snapshot.py energy_rollup_store.py energy_rollup_refresh.py; do
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/dependency"
    cmp "$WORK/dependency" "$ROLLUP/$f"
done
FILES=("${OLD[@]}")
for f in "${ASSETS[@]}"; do FILES+=("static/$f"); done
for f in "${FILES[@]}"; do
    mkdir -p "$WORK/base/$(dirname "$f")" "$WORK/new/$(dirname "$f")"
    gituser show "$BASE:$PREFIX/$f" > "$WORK/base/$f"
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
    cmp "$WORK/base/$f" "$WEB/$f"
done
for f in "${NEW[@]}"; do
    test ! -e "$WEB/$f" && test ! -L "$WEB/$f"
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
done
for f in "${ASSETS[@]}"; do cmp "$WORK/base/static/$f" "$PUBLIC/$f"; done
# Preserve the actual baseline alias layout rather than assume symlinks.
declare -A ALIAS_KIND
for dir in "$WEB/static" "$PUBLIC"; do
    for f in "${PRIMARY[@]}"; do
        test -f "$dir/$f" && test ! -L "$dir/$f" || exit 1
    done
    for f in "${ALIASES[@]}"; do
        dst="$dir/$f"
        primary="$dir/app-parallel-twin-20261125.js"
        test -f "$dst"
        if [[ -L "$dst" ]]; then
            test "$(readlink -f "$dst")" = "$(readlink -f "$primary")"
            kind=symlink
        elif [[ "$dst" -ef "$primary" ]]; then
            kind=hardlink
        else
            kind=regular
        fi
        ALIAS_KIND["$dst"]=$kind
        echo "BASELINE_ALIAS=$dst:$kind"
        cmp "$WORK/new/static/$f" "$WORK/new/static/app-parallel-twin-20261125.js"
    done
done
for s in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer; do systemctl is-active "$s"; done
BEFORE=$(identity)
HTTP_BASE=$(http_status)
case "$HTTP_BASE" in 303|401) ;; *) echo "UNEXPECTED_HTTP=$HTTP_BASE"; exit 1;; esac
verify_http "$WORK/base"
echo BASELINE=PASS
BACKUP=$(mktemp -d /var/backups/rakurs-g4-g6.XXXXXXXX)
B=()
for f in "${FILES[@]}"; do B+=("${WEB#/}/$f"); done
for f in "${ASSETS[@]}"; do B+=("${PUBLIC#/}/$f"); done
for f in "${ROLLUP_OLD[@]}"; do B+=("${ROLLUP#/}/$f"); done
tar -cpf "$BACKUP/files.tar" -C / "${B[@]}"
tar -tf "$BACKUP/files.tar" >/dev/null
tar -dpf "$BACKUP/files.tar" -C /
echo "BACKUP=$BACKUP"
replace(){
    local src=$1 dst=$2 reference=$3 tmp
    tmp=$(mktemp "$(dirname "$dst")/.g4g6.XXXXXXXX")
    install -o "$(stat -c %u "$reference")" -g "$(stat -c %g "$reference")" -m "$(stat -c %a "$reference")" "$src" "$tmp"
    mv -fT "$tmp" "$dst"
}
# Validate staged Python and static payloads.
python3 -m py_compile "$WORK/new/"*.py "$WORK/worker-new/"*.py
for f in "${PRIMARY[@]}"; do node --check "$WORK/new/static/$f"; done
python3 - "$WORK/new" <<'PY'
import hashlib,re,sys
from pathlib import Path
root=Path(sys.argv[1])
def blob(path):
    b=path.read_bytes()
    return "git-"+hashlib.sha1(f"blob {len(b)}\0".encode()+b).hexdigest()[:16]
html=(root/"templates/index.html").read_text()
for f in ("rakurs-v7-model.js","rakurs-v7.js","app-parallel-twin-20261125.js"):
    assert f'/static/{f}?v={blob(root/"static"/f)}' in html
app=(root/"static/app-parallel-twin-20261125.js").read_text()
assert 'key==="trends"?"'+blob(root/"static/rakurs-trend-routes.js")+'"' in app
print("STAGED_ASSET_VERSIONS=PASS")
PY
# Same closed six-hour archive window, far enough from the live cutoff.
BENCH_END=$(date -u -d '45 minutes ago' +%Y-%m-%dT%H:%M:00)
benchmark(){
    local label=$1 out=$2
    runuser -u rakurs -- env PYTHONPATH=/opt/rakurs PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 20s /var/lib/rakurs/.venv/bin/python -B - "$BENCH_END" "$label" > "$out" <<'PY'
import hashlib,json,sys,time
from datetime import datetime,timedelta
from standalone import app as m,site_history as h
end=datetime.fromisoformat(sys.argv[1])
start=end-timedelta(hours=6)
with m.app.app_context():
    t=time.monotonic()
    r=h.load(m.open_db,m.parallel_registered_devices(),start,end)
    elapsed=round((time.monotonic()-t)*1000,2)
    assert r.get("scenarios") and all(s["buckets"] for s in r["scenarios"].values())
    assert any(s["covered_seconds"]>0 for s in r["scenarios"].values())
    perf=r.pop("performance")
    r.pop("source_cutoff_utc",None)
    # The source rows and every Decimal bucket are included.
    digest=hashlib.sha256(json.dumps(m.serialize(r),sort_keys=True,separators=(",",":")).encode()).hexdigest()
    print(json.dumps({"label":sys.argv[2],"start":str(start),"end":str(end),"elapsed_ms":elapsed,"performance":perf,"sha256":digest}))
PY
    cat "$out"
}
benchmark before "$WORK/before.json"
ARMED=1
systemctl stop "$ROLLUP_TIMER"
# Let an in-flight oneshot finish rather than interrupt a derived transaction.
for i in {1..100}; do
    [[ "$(systemctl show "$ROLLUP_UNIT" -p ActiveState --value)" != activating ]] && break
    sleep 1
done
test "$(systemctl show "$ROLLUP_UNIT" -p ActiveState --value)" != activating
systemctl stop "$ROLLUP_UNIT" "$UNIT"
for f in "${ROLLUP_OLD[@]}"; do replace "$WORK/worker-new/$f" "$ROLLUP/$f" "$ROLLUP/$f"; done
for f in "${ROLLUP_NEW[@]}"; do replace "$WORK/worker-new/$f" "$ROLLUP/$f" "$ROLLUP/site_history.py"; done
for f in "${ROLLUP_OLD[@]}" "${ROLLUP_NEW[@]}"; do cmp "$WORK/worker-new/$f" "$ROLLUP/$f"; done
for f in "${OLD[@]}"; do replace "$WORK/new/$f" "$WEB/$f" "$WEB/$f"; done
for f in "${NEW[@]}"; do replace "$WORK/new/$f" "$WEB/$f" "$WEB/app.py"; done
for f in "${PRIMARY[@]}"; do
    replace "$WORK/new/static/$f" "$WEB/static/$f" "$WEB/static/$f"
    replace "$WORK/new/static/$f" "$PUBLIC/$f" "$PUBLIC/$f"
done
for dir in "$WEB/static" "$PUBLIC"; do
    for f in "${ALIASES[@]}"; do
        dst="$dir/$f"
        case "${ALIAS_KIND[$dst]}" in
            symlink) ;; # Keep the existing link and its target string.
            hardlink)
                tmp=$(mktemp "$dir/.alias.XXXXXXXX")
                rm "$tmp"
                ln "$dir/app-parallel-twin-20261125.js" "$tmp"
                mv -fT "$tmp" "$dst"
                ;;
            regular)
                replace "$WORK/new/static/$f" "$dst" "$dst"
                ;;
            *) exit 1 ;;
        esac
    done
done
for f in "${FILES[@]}" "${NEW[@]}"; do cmp "$WORK/new/$f" "$WEB/$f"; done
for f in "${ASSETS[@]}"; do cmp "$WORK/new/static/$f" "$PUBLIC/$f"; done
for dir in "$WEB/static" "$PUBLIC"; do
    for f in "${ALIASES[@]}"; do
        dst="$dir/$f"
        primary="$dir/app-parallel-twin-20261125.js"
        case "${ALIAS_KIND[$dst]}" in
            symlink) test -L "$dst"; test "$(readlink -f "$dst")" = "$(readlink -f "$primary")" ;;
            hardlink) test ! -L "$dst"; test "$dst" -ef "$primary" ;;
            regular) test ! -L "$dst"; test ! "$dst" -ef "$primary" ;;
            *) exit 1 ;;
        esac
        echo "ALIAS_PRESERVED=$dst:${ALIAS_KIND[$dst]}"
    done
done
systemctl start "$UNIT"
ready
verify_http "$WORK/new"
benchmark after "$WORK/after.json"
python3 - "$WORK/before.json" "$WORK/after.json" <<'PY'
import json,sys
a,b=(json.load(open(p)) for p in sys.argv[1:])
assert a["sha256"]==b["sha256"], "Archive report changed: possible concurrent replay or regression"
print("V2_EXACT_REPORT=PASS")
print("V2_6H_BEFORE_MS="+str(a["elapsed_ms"]))
print("V2_6H_AFTER_MS="+str(b["elapsed_ms"]))
print("V2_6H_SPEEDUP="+str(round(a["elapsed_ms"]/max(b["elapsed_ms"],.001),3)))
PY
# One existing worker run refreshes yesterday/today; only derived V2 rows.
systemctl start "$ROLLUP_UNIT"
test "$(systemctl show "$ROLLUP_UNIT" -p Result --value)" = success
journalctl -u "$ROLLUP_UNIT" -n 5 --no-pager -o cat
# Compare actual materialized and raw reports at one stable fixed window.
runuser -u rakurs -- env PYTHONPATH=/opt/rakurs PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 30s /var/lib/rakurs/.venv/bin/python -B - "$BENCH_END" <<'PY'
import json,sys,time
from datetime import datetime,timedelta
from standalone import app as m,site_history as h
end=datetime.fromisoformat(sys.argv[1])
start=end-timedelta(hours=6)
with m.app.app_context():
    devices=m.parallel_registered_devices()
    def read(cached):
        t=time.monotonic()
        r=h.load(m.open_db,devices,start,end,use_materialized=cached)
        return r,round((time.monotonic()-t)*1000,2)
    raw,a=read(False)
    cache,b=read(True)
    assert cache.get("history_origin")=="persisted_v2_with_exact_raw_edges",cache.get("performance")
    assert cache["materialized_buckets"]>=60
    assert cache["source_signature"]==raw["source_signature"]
    for scenario in cache["scenarios"].values():
        for bucket in scenario["buckets"]:
            bucket.pop("history_origin",None)
            bucket.pop("snapshot_cutoff_utc",None)
    assert m.serialize(cache["scenarios"])==m.serialize(raw["scenarios"]), "Materialized/raw values differ; investigate replay or late writes"
    print("V2_MATERIALIZED_EXACT=PASS")
    print(json.dumps({"raw_ms":a,"materialized_ms":b,"speedup":round(a/max(b,.001),3),"buckets":cache["materialized_buckets"]}))
PY
systemctl start "$ROLLUP_TIMER"
test "$BEFORE" = "$(identity)"
for s in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer; do systemctl is-active "$s"; done
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
ARMED=0
echo "RELEASE_ACCEPTED_SHA=$EXPECTED"
echo POLLER_DECODER_NGINX_UNCHANGED=PASS
echo MYSQL_SCHEMA_CHANGES=0
echo MODBUS_COMMANDS_SENT=0
echo MYSQL_WRITES=DERIVED_V2_ONLY
echo V166_G4_G6_MAIN_DEPLOY=PASS
echo "RECOVERY_DIRECTORY=$BACKUP"
ROOT
