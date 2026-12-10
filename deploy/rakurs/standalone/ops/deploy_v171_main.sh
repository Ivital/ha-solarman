#!/usr/bin/env bash
# V171: pinned main-only Web release. SQL provisioning is a separate DBA action.
set -Eeuo pipefail
umask 077
BASE=f945783b4b7c7329051d97f36a5797708ef5e3cd
ACCEPTED=7d1c0c5f7ac4fc15efadd3c0c910857546061f28
EXPECTED=${1:?Green main SHA required}
[[ "$EXPECTED" =~ ^[a-f0-9]{40}$ ]]
cd /home/ivital/deye-monitoring-src
REPO=$PWD
PREFIX=deploy/rakurs/standalone
REPORT="$HOME/RAKURS-V171-DEPLOY-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
trap 'rc=$?; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
git fetch origin main
test "$(git rev-parse origin/main)" = "$EXPECTED"
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
git merge-base --is-ancestor "$ACCEPTED" "$EXPECTED"
test "$(git diff --name-only "$ACCEPTED" "$EXPECTED")" = "$PREFIX/ops/deploy_v171_main.sh"
case "$(git rev-parse HEAD)" in "$BASE"|089a0254504eef4523bc3323a0a83ded41c375d6|"$EXPECTED") ;; *) exit 1;; esac
sudo -v
git merge --ff-only "$EXPECTED"
sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- "$REPO" "$(id -un)" "$BASE" "$EXPECTED" <<'ROOT'
set -Eeuo pipefail
umask 077
REPO=$1 OPERATOR=$2 BASE=$3 EXPECTED=$4
PREFIX=deploy/rakurs/standalone
WEB=/opt/rakurs/standalone
UNIT=rakurs-standalone.service
DOMAIN=rakurs.zakryttya.org.ua
WORK=$(mktemp -d /tmp/rakurs-v171-deploy.XXXXXXXX)
BACKUP=
ARMED=0
OLD=(app.py energy_common_window.py energy_integral_audit.py)
NEW=(archive_integrity.py site_history.py site_rollup.py site_rollup_store.py)
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
identity(){ systemctl show rakurs-poller.service rakurs-decoder.service nginx.service -p Id -p MainPID -p ExecMainStartTimestampMonotonic; }
status(){ curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 5 -sS -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/status"; }
ready(){
    for i in {1..12}; do
        if [[ "$(status || true)" == "$HTTP_BASE" ]] && systemctl is-active --quiet "$UNIT"; then return 0; fi
        sleep 1
    done
    return 1
}
restore(){
    systemctl stop "$UNIT" || return 1
    local f
    for f in "${OLD[@]}" "${NEW[@]}"; do rm -f "$WEB/$f" || return 1; done
    tar -xpf "$BACKUP/files.tar" -C / || return 1
    systemctl start "$UNIT" || return 1
    ready || return 1
    for f in "${OLD[@]}"; do cmp "$WORK/base/$f" "$WEB/$f" || return 1; done
}
finish(){
    local rc=$?
    trap - EXIT ERR INT TERM
    set +e
    if ((ARMED)); then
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
mkdir "$WORK/base" "$WORK/new"
for f in "${OLD[@]}"; do
    gituser show "$BASE:$PREFIX/$f" > "$WORK/base/$f"
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
    test -f "$WEB/$f"
    test ! -L "$WEB/$f"
    cmp "$WORK/base/$f" "$WEB/$f"
done
for f in "${NEW[@]}"; do
    test ! -e "$WEB/$f"
    test ! -L "$WEB/$f"
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
done
for s in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer; do systemctl is-active "$s"; done
BEFORE=$(identity)
HTTP_BASE=$(status)
case "$HTTP_BASE" in 303|401) ;; *) exit 1;; esac
BACKUP=$(mktemp -d /var/backups/rakurs-v171.XXXXXXXX)
B=()
for f in "${OLD[@]}"; do B+=("${WEB#/}/$f"); done
tar -cpf "$BACKUP/files.tar" -C / "${B[@]}"
tar -dpf "$BACKUP/files.tar" -C /
echo "BACKUP=$BACKUP"
replace(){
    local src=$1 dst=$2 ref=$3 tmp
    tmp=$(mktemp "$WEB/.v171.XXXXXXXX")
    install -o "$(stat -c %u "$ref")" -g "$(stat -c %g "$ref")" -m "$(stat -c %a "$ref")" "$src" "$tmp"
    mv -fT "$tmp" "$dst"
}
# Check dependencies using the actual deployed web tree, NOT the full Git tree.
# The worker-only refresh module is intentionally excluded.
mkdir "$WORK/stage"
chmod 755 "$WORK" "$WORK/stage"
cp -a "$WEB" "$WORK/stage/standalone"
for f in "${OLD[@]}" "${NEW[@]}"; do
    install -m 0644 "$WORK/new/$f" "$WORK/stage/standalone/$f"
done
ln -s /opt/rakurs/signal_catalog.json "$WORK/stage/signal_catalog.json"
(
    cd "$WORK/stage"
    runuser -u rakurs -- env PYTHONPATH="$WORK/stage" PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 15s /var/lib/rakurs/.venv/bin/python -B - "$WORK/stage" <<'PY'
from pathlib import Path
import sys
from standalone import app as m,site_history as h,archive_integrity as g,site_rollup_store as s
assert Path(h.__file__).resolve()==Path(sys.argv[1])/"standalone/site_history.py"
assert {"/api/v1/parallel/site-history","/api/v1/archive/gaps","/api/v1/parallel/site-rollup"}<={r.rule for r in m.app.url_map.iter_rules()}
print("WEB_STAGED_IMPORTS=PASS")
PY
)
ARMED=1
systemctl stop "$UNIT"
for f in "${OLD[@]}"; do replace "$WORK/new/$f" "$WEB/$f" "$WEB/$f"; done
for f in "${NEW[@]}"; do replace "$WORK/new/$f" "$WEB/$f" "$WEB/app.py"; done
for f in "${OLD[@]}" "${NEW[@]}"; do cmp "$WORK/new/$f" "$WEB/$f"; done
systemctl start "$UNIT"
ready
cd /opt/rakurs
runuser -u rakurs -- env PYTHONPATH=/opt/rakurs PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 25s /var/lib/rakurs/.venv/bin/python -B - <<'PY'
from datetime import timedelta
from pathlib import Path
from standalone import app as m,site_history as h,archive_integrity as g,site_rollup_store as s
assert Path(h.__file__).resolve()==Path("/opt/rakurs/standalone/site_history.py")
routes={x.rule for x in m.app.url_map.iter_rules()}
assert {"/api/v1/parallel/site-history","/api/v1/archive/gaps","/api/v1/parallel/site-rollup"}<=routes
with m.app.app_context():
    db=m.conn()
    with db.cursor() as c:c.execute("START TRANSACTION READ ONLY")
    try:
        devices=m.parallel_registered_devices()
        end=m.rows("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]-timedelta(minutes=5)
    finally:db.rollback()
r=h.load(m.open_db,devices,end-timedelta(minutes=5),end)
assert r["method"]==h.METHOD and len(r["sources"])==10 and set(r["scenarios"])==set(h.SCOPES)
assert len(h.csv_rows(r).splitlines())>1
print("INSTALLED_SITE_HISTORY=PASS",r["performance"])
print("INSTALLED_ROUTES=PASS")
PY
test "$BEFORE" = "$(identity)"
for s in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer; do systemctl is-active "$s"; done
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
ARMED=0
echo "RELEASE_ACCEPTED_SHA=$EXPECTED"
echo POLLER_DECODER_NGINX_UNCHANGED=PASS
echo MYSQL_SCHEMA_CHANGES=0
echo MODBUS_COMMANDS_SENT=0
echo V171_MAIN_DEPLOY=PASS
echo "RECOVERY_DIRECTORY=$BACKUP"
ROOT
