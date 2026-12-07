#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
cd /home/ivital/deye-monitoring-src
BASE=8153a67d0bde3ed02e4fb154589662663b5afba5
EXPECTED=67cb5a2bc517a50aa438210333684016e7150090
BRANCH=feature/rakurs-v103-materialized-history
MODE=${1:---check}
case "$MODE" in --check|--apply) ;; *) exit 2;; esac
REPORT="$HOME/RAKURS-V103-3-$(date +%Y%m%d-%H%M%S).log"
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
WEB=/opt/rakurs/standalone
PUBLIC=/var/www/rakurs-static
PREFIX=deploy/rakurs/standalone
DOMAIN=rakurs.zakryttya.org.ua
UNIT=rakurs-standalone.service
TIMER=rakurs-history-cache.timer
BUILDER=rakurs-history-cache.service
SYSTEM=/etc/systemd/system
DROP="$SYSTEM/$UNIT.d/90-history-cache.conf"
CACHE=/var/cache/rakurs-history
PYTHON=/var/lib/rakurs/.venv/bin/python
ASSETS=(rakurs-v7-model.js app-parallel-twin-20261125.js app.js app-stable-20261124.js)
PRIMARY=(rakurs-v7-model.js app-parallel-twin-20261125.js)
BACKEND=(app.py templates/index.html)
NEW=(history_materialized.py history_cache.py)
WORK=$(mktemp -d /tmp/rakurs-v103-deploy.XXXXXXXX)
TESTROOT=$(runuser -u rakurs -- mktemp -d /tmp/rakurs-v103-check.XXXXXXXX)
CANDIDATE="$TESTROOT/deploy/rakurs"
ARMED=0
CACHE_CREATED=0
BACKUP=
pid(){ systemctl show "$1" -p MainPID --value; }
ready(){
    local code
    for i in {1..12}; do
        code=$(curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 5 -sS -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/status" || true)
        if [[ "$code" == 401 ]] && systemctl is-active --quiet "$UNIT"; then
            echo PROTECTED_HTTP=401
            return 0
        fi
        sleep 1
    done
    return 1
}
verify_http(){
    local source=$1 f
    for f in "${ASSETS[@]}"; do
        curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 8 -fsS "https://$DOMAIN/static/$f" -o "$WORK/http.tmp" || return 1
        cmp "$WORK/http.tmp" "$source/static/$f" || return 1
        echo "HTTPS_MATCH=$f"
    done
}
restore(){
    systemctl disable --now "$TIMER" || true
    systemctl stop "$BUILDER" || true
    systemctl stop "$UNIT" || return 1
    rm -f "$DROP" "$SYSTEM/$BUILDER" "$SYSTEM/$TIMER" || return 1
    local f
    for f in "${ASSETS[@]}"; do rm -f "$WEB/static/$f" "$PUBLIC/$f" || return 1; done
    cp -a "$BACKUP/web/static/." "$WEB/static/" || return 1
    cp -a "$BACKUP/public/." "$PUBLIC/" || return 1
    for f in "${BACKEND[@]}"; do cp -a "$BACKUP/web/$f" "$WEB/$f" || return 1; done
    for f in "${NEW[@]}"; do rm -f "$WEB/$f" || return 1; done
    # Preserve only the newly created derived cache for diagnosis, and make
    # a retry possible. Never overwrite an existing unrelated cache.
    if [[ "$CACHE_CREATED" == 1 && -e "$CACHE/history.sqlite3" ]]; then
        mv "$CACHE/history.sqlite3" "$BACKUP/history-cache.failed.sqlite3" || return 1
    fi
    systemctl daemon-reload || return 1
    systemctl start "$UNIT" || return 1
    ready && verify_http "$WORK/base" || return 1
}
onexit(){
    local rc=$?
    trap - EXIT ERR INT TERM
    set +e
    if [[ "$ARMED" == 1 ]]; then
        echo '=== ROLLBACK ==='
        if restore; then echo ROLLBACK=PASS; else echo "ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        ((rc!=0)) || rc=1
    fi
    rm -rf -- "$WORK" "$TESTROOT"
    exit "$rc"
}
trap onexit EXIT
trap 'echo "ERROR_LINE=$LINENO"' ERR
trap 'exit 130' INT
trap 'exit 143' TERM
git_as_user(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
git_as_user archive "$EXPECTED" | runuser -u rakurs -- tar -xf - -C "$TESTROOT"
FILES=("${BACKEND[@]}")
for f in "${ASSETS[@]}"; do FILES+=("static/$f"); done
for f in "${FILES[@]}"; do
    mkdir -p "$WORK/base/$(dirname "$f")" "$WORK/new/$(dirname "$f")"
    git_as_user show "$BASE:$PREFIX/$f" > "$WORK/base/$f"
    git_as_user show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
    cmp "$WORK/base/$f" "$WEB/$f"
done
for f in common_power_history.py energy_common_window.py; do
    git_as_user show "$BASE:$PREFIX/$f" | cmp - "$WEB/$f"
done
for f in "${ASSETS[@]}"; do cmp "$WORK/base/static/$f" "$PUBLIC/$f"; done
for f in "${NEW[@]}"; do test ! -e "$WEB/$f"; done
for f in "$DROP" "$SYSTEM/$BUILDER" "$SYSTEM/$TIMER" "$CACHE/history.sqlite3"; do test ! -e "$f"; done
for f in app.js app-stable-20261124.js; do
    test "$(readlink "$WEB/static/$f")" = app-parallel-twin-20261125.js
    test "$PUBLIC/$f" -ef "$PUBLIC/app-parallel-twin-20261125.js"
done
test "$(stat -c %a "$WEB/static")" = 750
test "$(stat -c %a "$PUBLIC")" = 755
for s in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service; do systemctl is-active "$s"; done
POLL_PID=$(pid rakurs-poller.service)
DECODER_PID=$(pid rakurs-decoder.service)
NGINX_PID=$(pid nginx.service)
ready
verify_http "$WORK/base"
echo '=== REGRESSION ==='
for f in test_rakurs_v103_materialized_history.py test_rakurs_v103_history_cache.py test_rakurs_v101_aligned_history.py; do
    runuser -u rakurs -- "$PYTHON" -B "$TESTROOT/tests/$f"
done
# The operator's repository may be below a home directory inaccessible
# to rakurs. Inherit a working directory the service UID can traverse.
# This node:test file runs all tests and exits nonzero on failure even when
# invoked directly; avoid the extra child-process spawn of node --test.
(
    cd "$TESTROOT"
    runuser -u rakurs -- /usr/bin/node "$TESTROOT/tests/test_rakurs_common_overview_history.js"
    for f in "${PRIMARY[@]}"; do
        runuser -u rakurs -- /usr/bin/node --check "$CANDIDATE/standalone/static/$f"
    done
)
envrun(){
    runuser -u rakurs -- env PYTHONPATH="$1" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret RAKURS_HISTORY_CACHE_FILE="$2" timeout 60s "$PYTHON" -B -P -m standalone.history_cache --sqlite "$2" --days 7 --benchmark
}
echo '=== REAL API PREFLIGHT ==='
envrun "$CANDIDATE" "$TESTROOT/history.sqlite3" | tee "$WORK/preflight.log"
awk '/^API_CACHE_SECONDS / {found=1;if ($2>0.5) exit 1} END {if(!found) exit 1}' "$WORK/preflight.log"
grep -qx 'RAKURS_V103_1_CACHE=PASS' "$WORK/preflight.log"
grep -qx 'API_UTC_GRID_EXACT_EDGES=PASS' "$WORK/preflight.log"
awk '/^API_UTC_GRID_CLIPPED_SECONDS / {found=1;if ($2>0.5) exit 1} END {if(!found) exit 1}' "$WORK/preflight.log"
if [[ "$MODE" == --check ]]; then
    echo RAKURS_V103_3_PREFLIGHT=PASS
    echo DEPLOYMENT_CHANGES=0
    exit 0
fi
echo '=== PREPARE SYSTEMD ==='
cat > "$WORK/$BUILDER" <<'UNITFILE'
[Unit]
Description=RAKURS verified derived five-minute history refresh
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=rakurs
Group=rakurs
WorkingDirectory=/opt/rakurs
Environment=PYTHONNOUSERSITE=1
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=RAKURS_DB_USER=rakurs_web
Environment=RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password
Environment=RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret
Environment=RAKURS_MYSQL_REQUIRE_TLS=1
Environment=RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem
ExecStart=/var/lib/rakurs/.venv/bin/python -B -P -m standalone.history_cache --sqlite /var/cache/rakurs-history/history.sqlite3 --days 7
Environment=PYTHONPATH=/opt/rakurs
CacheDirectory=rakurs-history
CacheDirectoryMode=0700
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
PrivateDevices=true
NoNewPrivileges=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
RestrictSUIDSGID=true
LockPersonality=true
UMask=0077
MemoryMax=256M
TasksMax=32
Nice=10
TimeoutStartSec=60
UNITFILE
cat > "$WORK/$TIMER" <<'UNITFILE'
[Unit]
Description=Refresh RAKURS derived history every two minutes

[Timer]
OnBootSec=30s
OnUnitInactiveSec=120s
AccuracySec=10s
Unit=rakurs-history-cache.service

[Install]
WantedBy=timers.target
UNITFILE
cat > "$WORK/history.conf" <<'UNITFILE'
[Service]
Environment=RAKURS_HISTORY_CACHE_FILE=/var/cache/rakurs-history/history.sqlite3
UNITFILE
systemd-analyze verify "$WORK/$BUILDER" "$WORK/$TIMER"
echo '=== BACKUP ==='
BACKUP=$(mktemp -d /var/backups/rakurs-v103-3-XXXXXXXX)
mkdir -p "$BACKUP/web/static" "$BACKUP/web/templates" "$BACKUP/public"
W=(); P=()
for f in "${ASSETS[@]}"; do W+=("$WEB/static/$f"); P+=("$PUBLIC/$f"); done
cp -a -- "${W[@]}" "$BACKUP/web/static/"
cp -a -- "${P[@]}" "$BACKUP/public/"
for f in "${BACKEND[@]}"; do cp -a "$WEB/$f" "$BACKUP/web/$f"; cmp "$WORK/base/$f" "$BACKUP/web/$f"; done
for f in "${ASSETS[@]}"; do cmp "$WORK/base/static/$f" "$BACKUP/web/static/$f"; cmp "$WORK/base/static/$f" "$BACKUP/public/$f"; done
echo "BACKUP=$BACKUP"
replace(){
    local src=$1 dst=$2 tmp
    test -f "$dst"
    test ! -L "$dst"
    tmp=$(mktemp "$(dirname "$dst")/.v103.XXXXXXXX")
    install -o "$(stat -c %u "$dst")" -g "$(stat -c %g "$dst")" -m "$(stat -c %a "$dst")" "$src" "$tmp"
    mv -fT "$tmp" "$dst"
}
ARMED=1
systemctl stop "$UNIT"
for f in "${BACKEND[@]}"; do replace "$WORK/new/$f" "$WEB/$f"; done
for f in "${NEW[@]}"; do
    install -o "$(stat -c %u "$WEB/app.py")" -g "$(stat -c %g "$WEB/app.py")" -m "$(stat -c %a "$WEB/app.py")" "$CANDIDATE/standalone/$f" "$WEB/$f"
done
for f in "${PRIMARY[@]}"; do
    replace "$WORK/new/static/$f" "$WEB/static/$f"
    replace "$WORK/new/static/$f" "$PUBLIC/$f"
done
for f in app.js app-stable-20261124.js; do
    T=$(mktemp "$PUBLIC/.alias.XXXXXXXX")
    rm "$T"
    ln "$PUBLIC/app-parallel-twin-20261125.js" "$T"
    mv -fT "$T" "$PUBLIC/$f"
done
install -d -o rakurs -g rakurs -m 0700 "$CACHE"
test ! -e "$CACHE/history.sqlite3"
CACHE_CREATED=1
install -o rakurs -g rakurs -m 0600 "$TESTROOT/history.sqlite3" "$CACHE/history.sqlite3"
install -d -m 0755 "$(dirname "$DROP")"
install -m 0644 "$WORK/history.conf" "$DROP"
install -m 0644 "$WORK/$BUILDER" "$SYSTEM/$BUILDER"
install -m 0644 "$WORK/$TIMER" "$SYSTEM/$TIMER"
systemctl daemon-reload
for f in "${FILES[@]}"; do cmp "$WORK/new/$f" "$WEB/$f"; done
for f in "${NEW[@]}"; do cmp "$CANDIDATE/standalone/$f" "$WEB/$f"; done
for f in "${ASSETS[@]}"; do cmp "$WORK/new/static/$f" "$PUBLIC/$f"; done
systemctl start "$UNIT"
ready
verify_http "$WORK/new"
echo '=== INSTALLED API ACCEPTANCE ==='
envrun /opt/rakurs "$CACHE/history.sqlite3" | tee "$WORK/post.log"
awk '/^API_CACHE_SECONDS / {found=1;if ($2>0.5) exit 1} END {if(!found) exit 1}' "$WORK/post.log"
grep -qx 'RAKURS_V103_1_CACHE=PASS' "$WORK/post.log"
grep -qx 'API_UTC_GRID_EXACT_EDGES=PASS' "$WORK/post.log"
awk '/^API_UTC_GRID_CLIPPED_SECONDS / {found=1;if ($2>0.5) exit 1} END {if(!found) exit 1}' "$WORK/post.log"
systemctl start "$BUILDER"
systemctl enable --now "$TIMER"
systemctl is-active "$TIMER"
systemctl show "$BUILDER" -p Result -p ExecMainStatus
test "$(systemctl show "$BUILDER" -p Result --value)" = success
for s in "$UNIT" rakurs-poller.service rakurs-decoder.service nginx.service; do systemctl is-active "$s"; done
test "$(pid rakurs-poller.service)" = "$POLL_PID"
test "$(pid rakurs-decoder.service)" = "$DECODER_PID"
test "$(pid nginx.service)" = "$NGINX_PID"
ARMED=0
echo 'POLLER_RESTARTED=NO'
echo 'DECODER_RESTARTED=NO'
echo 'NGINX_RESTARTED=NO'
echo 'MYSQL_SCHEMA_CHANGES=0'
echo 'CSS_CHANGES=0'
echo "RELEASE_ACCEPTED_SHA=$EXPECTED"
echo 'RAKURS_V103_3_CACHE_DEPLOY=PASS'
echo "RECOVERY_DIRECTORY=$BACKUP"
ROOT
echo "REPORT=$REPORT"
