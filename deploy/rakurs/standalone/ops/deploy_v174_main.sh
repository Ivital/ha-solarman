#!/usr/bin/env bash
# Install only a pinned, accepted main release. No database or collector changes.
set -Eeuo pipefail
umask 077
BASE=39a3acb3f309c7099aec659e904be6c4f0dae397
EXPECTED=${1:?Provide green main SHA}
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ ]]
cd /home/ivital/deye-monitoring-src
REPO=$PWD
PREFIX=deploy/rakurs/standalone
REPORT="$HOME/RAKURS-V174-DEPLOY-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
trap 'rc=$?; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
git fetch origin main
test "$(git rev-parse origin/main)" = "$EXPECTED"
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
git merge-base --is-ancestor "$BASE" "$EXPECTED"
# Reject unrelated runtime changes in this narrowly scoped release.
test "$(git diff --name-only "$BASE" "$EXPECTED" -- "$PREFIX" | LC_ALL=C sort)" = "$(printf '%s\n' "$PREFIX/ops/deploy_v174_main.sh" "$PREFIX/static/rakurs-v7-model.js" "$PREFIX/templates/index.html" "$PREFIX/site_history.py" "$PREFIX/energy_common_window.py" | LC_ALL=C sort)"
case "$(git rev-parse HEAD)" in "$BASE"|"$EXPECTED") ;; *) echo UNEXPECTED_LOCAL_HEAD; exit 1;; esac
# Require the approved helper itself from the same main commit.
git show "$EXPECTED:$PREFIX/ops/deploy_v174_main.sh" >/dev/null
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
WORK=$(mktemp -d /tmp/rakurs-v174-deploy.XXXXXXXX)
BACKUP=
ARMED=0
OLD=(templates/index.html site_history.py energy_common_window.py)
NEW=()
PRIMARY=(rakurs-v7-model.js)
ALIASES=()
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
    systemctl stop "$UNIT" || return 1
    local f
    for f in "${OLD[@]}" "${NEW[@]}"; do rm -f "$WEB/$f" || return 1; done
    for f in "${ASSETS[@]}"; do rm -f "$WEB/static/$f" "$PUBLIC/$f" || return 1; done
    tar -xpf "$BACKUP/files.tar" -C / || return 1
    systemctl start "$UNIT" || return 1
    ready && verify_http "$WORK/base" || return 1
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
mkdir -p "$WORK/base" "$WORK/new"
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
BACKUP=$(mktemp -d /var/backups/rakurs-v174.XXXXXXXX)
B=()
for f in "${FILES[@]}"; do B+=("${WEB#/}/$f"); done
for f in "${ASSETS[@]}"; do B+=("${PUBLIC#/}/$f"); done
tar -cpf "$BACKUP/files.tar" -C / "${B[@]}"
tar -tf "$BACKUP/files.tar" >/dev/null
tar -dpf "$BACKUP/files.tar" -C /
echo "BACKUP=$BACKUP"
replace(){
    local src=$1 dst=$2 reference=$3 tmp
    tmp=$(mktemp "$(dirname "$dst")/.v174.XXXXXXXX")
    install -o "$(stat -c %u "$reference")" -g "$(stat -c %g "$reference")" -m "$(stat -c %a "$reference")" "$src" "$tmp"
    mv -fT "$tmp" "$dst"
}
# Validate staged Python and static payloads.
python3 -m py_compile "$WORK/new/site_history.py" "$WORK/new/energy_common_window.py"
for f in "${PRIMARY[@]}"; do node --check "$WORK/new/static/$f"; done
python3 - "$WORK/new" <<'PY'
import hashlib,re,sys
from pathlib import Path
root=Path(sys.argv[1])
def blob(path):
    b=path.read_bytes()
    return "git-"+hashlib.sha1(f"blob {len(b)}\0".encode()+b).hexdigest()[:16]
html=(root/"templates/index.html").read_text()
for f in ("rakurs-v7-model.js",):
    assert f'/static/{f}?v={blob(root/"static"/f)}' in html
print("STAGED_ASSET_VERSIONS=PASS")
PY
# Same closed six-hour archive window, far enough from the live cutoff.
BENCH_END=$(date -u -d '15 minutes ago' +%Y-%m-%dT%H:%M:00)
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
systemctl stop "$UNIT"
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
test "$BEFORE" = "$(identity)"
for s in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer; do systemctl is-active "$s"; done
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
ARMED=0
echo "RELEASE_ACCEPTED_SHA=$EXPECTED"
echo POLLER_DECODER_NGINX_UNCHANGED=PASS
echo MYSQL_SCHEMA_CHANGES=0
echo MODBUS_COMMANDS_SENT=0
echo V174_MAIN_DEPLOY=PASS
echo "RECOVERY_DIRECTORY=$BACKUP"
ROOT
