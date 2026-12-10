#!/usr/bin/env bash
# Install only a pinned, accepted main release. No database or collector changes.
set -Eeuo pipefail
umask 077
BASE=b17c0b79aaed50e6396f7000e7af0d8434eea384
EXPECTED=${1:?Provide green main SHA}
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ ]]
cd /home/ivital/deye-monitoring-src
REPO=$PWD
PREFIX=deploy/rakurs/standalone
REPORT="$HOME/RAKURS-V166-GEN-ENERGY-DEPLOY-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
trap 'rc=$?; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
git fetch origin main
test "$(git rev-parse origin/main)" = "$EXPECTED"
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
git merge-base --is-ancestor "$BASE" "$EXPECTED"
# Reject unrelated runtime changes in this narrowly scoped release.
EXPECTED_DIFF=$(printf '%s\n' "$PREFIX"/{ops/deploy_v166_gen_energy_main.sh,common_power_history.py,history_materialized.py,history_cache.py,site_rollup.py,templates/index.html,static/rakurs-v7-model.js,static/rakurs-v7.js,static/app-parallel-twin-20261125.js,static/app.js,static/app-stable-20261124.js} | LC_ALL=C sort)
test "$(git diff --name-only "$BASE" "$EXPECTED" -- "$PREFIX" | LC_ALL=C sort)" = "$EXPECTED_DIFF"
case "$(git rev-parse HEAD)" in "$BASE"|a88ca689f3d814c4a8672d1238d8167d84070e79|"$EXPECTED") ;; *) echo UNEXPECTED_LOCAL_HEAD; exit 1;; esac
# Require the approved helper itself from the same main commit.
git show "$EXPECTED:$PREFIX/ops/deploy_v166_gen_energy_main.sh" >/dev/null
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
WORK=$(mktemp -d /tmp/rakurs-gen-energy-deploy.XXXXXXXX)
BACKUP=
ARMED=0
OLD=(templates/index.html common_power_history.py history_materialized.py history_cache.py site_rollup.py)
NEW=()
PRIMARY=(rakurs-v7-model.js rakurs-v7.js app-parallel-twin-20261125.js)
ALIASES=(app.js app-stable-20261124.js)
HISTORY_TIMER=rakurs-history-cache.timer
HISTORY_UNIT=rakurs-history-cache.service
HISTORY_DB=/var/cache/rakurs-history/history.sqlite3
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
    systemctl stop "$HISTORY_TIMER" "$HISTORY_UNIT" "$UNIT" || return 1
    local f
    for f in "${OLD[@]}" "${NEW[@]}"; do rm -f "$WEB/$f" || return 1; done
    for f in "${ASSETS[@]}"; do rm -f "$WEB/static/$f" "$PUBLIC/$f" || return 1; done
    tar -xpf "$BACKUP/files.tar" -C / || return 1
    if [[ -f "$BACKUP/history.sqlite3" ]]; then
        cp -a "$BACKUP/history.sqlite3" "$HISTORY_DB.restore" || return 1
        mv -fT "$HISTORY_DB.restore" "$HISTORY_DB" || return 1
    fi
    systemctl start "$UNIT" || return 1
    ready && verify_http "$WORK/base" || return 1
    systemctl start "$HISTORY_TIMER" || return 1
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
BACKUP=$(mktemp -d /var/backups/rakurs-gen-energy.XXXXXXXX)
B=()
for f in "${FILES[@]}"; do B+=("${WEB#/}/$f"); done
for f in "${ASSETS[@]}"; do B+=("${PUBLIC#/}/$f"); done
tar -cpf "$BACKUP/files.tar" -C / "${B[@]}"
tar -tf "$BACKUP/files.tar" >/dev/null
tar -dpf "$BACKUP/files.tar" -C /
echo "BACKUP=$BACKUP"
replace(){
    local src=$1 dst=$2 reference=$3 tmp
    tmp=$(mktemp "$(dirname "$dst")/.genenergy.XXXXXXXX")
    install -o "$(stat -c %u "$reference")" -g "$(stat -c %g "$reference")" -m "$(stat -c %a "$reference")" "$src" "$tmp"
    mv -fT "$tmp" "$dst"
}
# Validate staged Python and static payloads.
python3 -m py_compile "$WORK/new/"*.py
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
print("STAGED_ASSET_VERSIONS=PASS")
PY
# No change to V2 daily worker. The existing aligned cache worker shares WEB.
systemctl is-active --quiet "$HISTORY_TIMER"
test "$(systemctl show "$HISTORY_UNIT" -p WorkingDirectory --value)" = /opt/rakurs
test -f "$HISTORY_DB"
systemctl stop "$HISTORY_TIMER"
# Keep the previous derived cache for rollback; no raw data are modified.
ARMED=1
for i in {1..60}; do
    [[ "$(systemctl show "$HISTORY_UNIT" -p ActiveState --value)" != activating ]] && break
    sleep 1
done
systemctl stop "$HISTORY_UNIT"
test ! -e "$HISTORY_DB-journal"
cp -a "$HISTORY_DB" "$BACKUP/history.sqlite3"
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
# Build the new derived cache using the installed timer's existing service.
systemctl start "$HISTORY_UNIT"
test "$(systemctl show "$HISTORY_UNIT" -p Result --value)" = success
runuser -u rakurs -- env PYTHONPATH=/opt/rakurs PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 20s /var/lib/rakurs/.venv/bin/python -B - <<'PY'
import json,time
from datetime import datetime,timedelta
from standalone import app as m,history_cache as c,common_power_history as h
with m.app.app_context():
    db=m.open_db()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT UTC_TIMESTAMP(6) AS utc")
            now=cur.fetchone()["utc"]
    finally:
        db.close()
    devices=m.parallel_registered_devices()
    def loader(a,b):
        return h.load_history(m.open_db,devices,a,b,aligned=True,utc_grid=True)
    hi=c.m.floor_grid(now-timedelta(minutes=10))
    lo=hi-timedelta(hours=1)+timedelta(seconds=13)
    t=time.monotonic()
    raw=loader(lo,hi)
    direct_ms=(time.monotonic()-t)*1000
    t=time.monotonic()
    cached=c.cached_report(c.DEFAULT_PATH,loader,lo,hi,now,utc_grid=True)
    cache_ms=(time.monotonic()-t)*1000
    assert raw["generator_history"]==h.GEN_HISTORY_VERSION
    assert raw["generator_mapping_state"]=="verified_binding"
    assert cached is not None and cached["generator_history"]==h.GEN_HISTORY_VERSION
    assert cached["buckets"]==raw["buckets"],"Aligned archive mismatch"
    gen=[b["generator_mean_kw"] for b in cached["buckets"]]
    assert any(v is not None for v in gen),"No confirmed GEN samples in acceptance interval"
    print("GEN_ALIGNED_ARCHIVE_EXACT=PASS")
    print(json.dumps({"buckets":len(gen),"gen_valid":sum(v is not None for v in gen),"raw_ms":round(direct_ms,2),"cache_ms":round(cache_ms,2),"materialized_buckets":cached["materialized_buckets"]}))
PY
systemctl start "$HISTORY_TIMER"
test "$BEFORE" = "$(identity)"
for s in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer; do systemctl is-active "$s"; done
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
ARMED=0
echo "RELEASE_ACCEPTED_SHA=$EXPECTED"
echo POLLER_DECODER_NGINX_UNCHANGED=PASS
echo MYSQL_SCHEMA_CHANGES=0
echo MODBUS_COMMANDS_SENT=0
echo V166_GEN_ENERGY_MAIN_DEPLOY=PASS
echo "RECOVERY_DIRECTORY=$BACKUP"
ROOT
