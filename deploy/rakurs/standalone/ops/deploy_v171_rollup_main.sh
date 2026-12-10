#!/usr/bin/env bash
# Install the separate V2 worker and timer from the exact green main commit.
# Existing V1 service, Web, collectors, schema, credentials and raw data are untouched.
set -Eeuo pipefail
umask 077
BASE=a4181d0e0024ecea21f901c78b31ae4aa340fefe
EXPECTED=${1:?Green main SHA required}
[[ "$EXPECTED" =~ ^[a-f0-9]{40}$ ]]
cd /home/ivital/deye-monitoring-src
REPO=$PWD
P=deploy/rakurs/standalone
REPORT="$HOME/RAKURS-V171-ROLLUP-ACTIVATE-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
trap 'rc=$?; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
git fetch origin main
test "$(git rev-parse origin/main)" = "$EXPECTED"
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
git merge-base --is-ancestor "$BASE" "$EXPECTED"
case "$(git rev-parse HEAD)" in "$BASE"|"$EXPECTED") ;; *) exit 1;; esac
EXPECTED_DIFF=$(printf '%s\n' "$P/ops/deploy_v171_rollup_main.sh" "$P/rollup-systemd/rakurs-site-rollup.service" "$P/rollup-systemd/rakurs-site-rollup.timer" "$P/site_rollup_refresh.py" | sort)
test "$(git diff --name-only "$BASE" "$EXPECTED" | sort)" = "$EXPECTED_DIFF"
sudo -v
git merge --ff-only "$EXPECTED"
sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- "$REPO" "$(id -un)" "$EXPECTED" <<'ROOT'
set -Eeuo pipefail
umask 077
REPO=$1 OPERATOR=$2 EXPECTED=$3
LIVE=/opt/rakurs-site-rollup
UNIT=rakurs-site-rollup.service
TIMER=rakurs-site-rollup.timer
STAGE=$(mktemp -d /opt/.rakurs-site-rollup.XXXXXXXX)
ARMED=0
COMMITTED=0
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
identity(){ systemctl show rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service -p Id -p MainPID -p ExecMainStartTimestampMonotonic; }
finish(){
    local rc=$?
    trap - EXIT ERR INT TERM
    set +e
    if ((ARMED && ! COMMITTED)); then
        systemctl disable --now "$TIMER" 2>/dev/null
        systemctl stop "$UNIT" 2>/dev/null
        rm -f "/etc/systemd/system/$TIMER" "/etc/systemd/system/$UNIT"
        systemctl daemon-reload
        rm -rf -- "$LIVE"
        echo V2_SERVICE_ROLLBACK=COMPLETE
        echo DERIVED_ROWS_IF_COMMITTED=PRESERVED
    fi
    rm -rf -- "$STAGE"
    exit "$rc"
}
trap finish EXIT
trap 'echo "ERROR_LINE=$LINENO"' ERR
trap 'exit 130' INT
trap 'exit 143' TERM
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
test "$(gituser branch --show-current)" = main
test ! -e "$LIVE" && test ! -L "$LIVE"
for f in "$UNIT" "$TIMER"; do
    test "$(systemctl show "$f" -p LoadState --value)" = not-found
    test ! -e "/etc/systemd/system/$f" && test ! -L "/etc/systemd/system/$f"
done
systemctl is-active --quiet rakurs-rollup.timer
BEFORE=$(identity)
gituser archive "$EXPECTED" deploy/rakurs | tar -x -C "$STAGE"
chmod -R a+rX "$STAGE"
chmod 755 "$STAGE"
test -d /opt/rakurs-rollup/packages
(
    cd "$STAGE"
    runuser -u rakurs-rollup -- env PYTHONPATH="$STAGE/deploy/rakurs:/opt/rakurs-rollup/packages" PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 /usr/bin/python3 -B -S -c 'from standalone import site_rollup_refresh,site_rollup_store; print("V2_STAGED_IMPORTS=PASS")'
)
systemd-analyze calendar '*-*-* *:07,22,37,52:00'
ARMED=1
mv -T "$STAGE" "$LIVE"
for f in "$UNIT" "$TIMER"; do
    install -o root -g root -m 0644 "$LIVE/deploy/rakurs/standalone/rollup-systemd/$f" "/etc/systemd/system/$f"
done
systemd-analyze verify "/etc/systemd/system/$UNIT" "/etc/systemd/system/$TIMER"
systemctl daemon-reload
systemctl start "$UNIT"
systemctl show "$UNIT" -p Result -p ExecMainStatus
test "$(systemctl show "$UNIT" -p Result --value)" = success
journalctl -u "$UNIT" -n 12 --no-pager -o cat
# Confirm committed data and actual installed Web period reader under the web UID.
cd /opt/rakurs
runuser -u rakurs -- env PYTHONPATH=/opt/rakurs PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 20s /var/lib/rakurs/.venv/bin/python -B - <<'PY'
import json
from datetime import datetime,timedelta
from time import monotonic
from standalone import app as m
from standalone.site_rollup_store import period_report,TABLE
from standalone.energy_period_rollup import ZONE
today=datetime.now(ZONE).date()
with m.app.app_context():
    db=m.conn()
    with db.cursor() as c:c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
    try:
        def query(sql,args=()):
            assert sql.startswith("SELECT ")
            return m.rows("SELECT /*+ MAX_EXECUTION_TIME(1500) */ "+sql[7:],args)
        recent=query("SELECT local_day,snapshot_utc,window_end_utc,source_signature FROM "+TABLE+" WHERE local_day BETWEEN %s AND %s ORDER BY local_day",(today-timedelta(days=1),today))
        assert [r["local_day"] for r in recent]==[today-timedelta(days=1),today],recent
        print("V2_RECENT_DAYS",json.dumps(recent,default=str))
        devices=m.parallel_registered_devices()
        for period in ("month","year"):
            t=monotonic()
            r=period_report(query,devices,today,period)
            assert r["cache"]=="persisted_v2" and len(r["scenarios"])==2
            assert any(s["available_days"]>0 for s in r["scenarios"].values()),r
            print("V2_PERIOD",json.dumps({"period":period,"elapsed_ms":round((monotonic()-t)*1000,2),"dirty_days":r["replay_dirty_days"],"scenarios":{k:{j:v[j] for j in ("state","available_days","elapsed_days","coverage_pct")} for k,v in r["scenarios"].items()}},default=str))
    finally:db.rollback()
PY
systemctl enable --now "$TIMER"
systemctl is-active --quiet "$TIMER"
systemctl is-enabled "$TIMER"
systemctl list-timers "$TIMER" --no-pager
systemctl is-active --quiet rakurs-rollup.timer
test "$BEFORE" = "$(identity)"
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
COMMITTED=1
echo V171_ROLLUP_V2_ACTIVATED=PASS
echo V1_AND_COLLECTORS_UNCHANGED=PASS
echo MYSQL_WRITES=DERIVED_V2_ONLY
echo MODBUS_COMMANDS_SENT=0
ROOT
