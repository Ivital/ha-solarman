#!/usr/bin/env bash
# Check-only V2 storage readiness; no schema, grants, services or archive changes.
set -Eeuo pipefail
umask 077
BASE=f945783b4b7c7329051d97f36a5797708ef5e3cd
EXPECTED=${1:?candidate SHA}
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ ]]
cd /home/ivital/deye-monitoring-src
REPO=$PWD
WORK=$(mktemp -d /tmp/rakurs-v171-rollup.XXXXXXXX)
REPORT="$HOME/RAKURS-V171-ROLLUP-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
trap 'rc=$?; rm -rf -- "$WORK"; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
sudo -v
git fetch origin main
test "$(git rev-parse HEAD)" = "$BASE"
test "$(git rev-parse origin/main)" = "$BASE"
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
git merge-base --is-ancestor "$BASE" "$EXPECTED"
git archive "$EXPECTED" deploy/rakurs | tar -x -C "$WORK"
chmod -R a+rX "$WORK"
chmod 755 "$WORK"
identity(){ systemctl show rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service -p Id -p MainPID -p ExecMainStartTimestampMonotonic; }
BEFORE=$(identity)
DAY=$(TZ=Europe/Kyiv date -d yesterday +%F)
cd "$WORK"
echo "=== FULL CLOSED DAY, DEDICATED READER ==="
sudo -u rakurs-rollup env PYTHONPATH="$WORK/deploy/rakurs:/opt/rakurs-rollup/packages" PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 timeout 45s /usr/bin/python3 -B -S -m standalone.site_rollup_refresh --from "$DAY" --through "$DAY"
echo "=== WEB READ PERMISSIONS AND V2 SCHEMA READINESS ==="
sudo -u rakurs env PYTHONPATH="$WORK/deploy/rakurs" PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 20s /var/lib/rakurs/.venv/bin/python -B - <<'PY'
import json
import pymysql
from standalone import app as m
from standalone.site_rollup_store import TABLE,REPLAY_TABLE
with m.app.app_context():
    db=m.conn()
    with db.cursor() as c:c.execute("START TRANSACTION READ ONLY")
    try:
        print("DB_UTC",m.rows("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"])
        for table in (TABLE,REPLAY_TABLE):
            try:
                data=m.rows("SELECT /*+ MAX_EXECUTION_TIME(1000) */ 1 AS present FROM "+table+" LIMIT 1")
                result={"readable":True,"has_rows":bool(data)}
            except pymysql.MySQLError as exc:
                if exc.args[0] not in (1142,1146):raise
                result={"readable":False,"mysql_error_code":exc.args[0]}
            print("TABLE_READINESS",json.dumps({"table":table,**result}))
        print("V1_ROLLUP_READABLE",bool(m.rows("SELECT 1 AS present FROM rakurs_energy_daily_rollups LIMIT 1")))
    finally:db.rollback()
PY
echo "=== EXISTING ROLLUP SERVICE ==="
systemctl is-active rakurs-rollup.timer
systemctl show rakurs-rollup.service -p Result -p ExecMainStatus
test "$BEFORE" = "$(identity)"
cd "$REPO"
test "$(git rev-parse HEAD)" = "$BASE"
test -z "$(git status --porcelain)"
echo V171_ROLLUP_CHECK_ONLY=PASS
echo MYSQL_PERSISTENT_WRITES=0
echo MODBUS_COMMANDS_SENT=0
echo V171_CANDIDATE_DEPLOYED=NO
