#!/usr/bin/env bash
# One integrated V170 web deployment, exact green main, no schema or poller changes.
set -Eeuo pipefail
umask 077
BASE=0708ba92e508ce41adb0058853751f0cf43e51ed
EXPECTED=${1:?SHA} RELEASE_RUN=${2:?release CI} INFRA_RUN=${3:?infra CI}
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ && "$RELEASE_RUN" =~ ^[0-9]+$ && "$INFRA_RUN" =~ ^[0-9]+$ && "$RELEASE_RUN" != "$INFRA_RUN" ]]
cd "$HOME/deye-monitoring-src"
P=deploy/rakurs/standalone
git fetch origin main
test "$(git rev-parse origin/main)" = "$EXPECTED"
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
case "$(git rev-parse HEAD)" in "$BASE"|"$EXPECTED") ;; *) exit 1;; esac
git merge-base --is-ancestor "$BASE" "$EXPECTED"
while read -r f; do
 case "$f" in
 "$P/site_measurement.py"|"$P/paired_snapshot.py"|"$P/battery_planning.py"|"$P/weather_status.py"|"$P/ops/deploy_v170_g4_integrated_main.sh"|"$P/V170_G4_INTEGRATED.md"|tests/test_rakurs_v170_site_measurement.py|tests/test_rakurs_v170_battery_planning.py|tests/test_rakurs_v170_weather_targets.py) ;;
 *) echo "OUT_OF_SCOPE=$f"; exit 1;;
 esac
done < <(git diff --name-only "$BASE" "$EXPECTED")
for RUN in "$RELEASE_RUN" "$INFRA_RUN"; do
 if [[ "$RUN" == "$RELEASE_RUN" ]]; then NAME="RAKURS release gate"; else NAME="RAKURS infrastructure and protocol"; fi
 RESULT=$(gh run view "$RUN" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status,conclusion --jq '[.workflowName,.headSha,.headBranch,.event,.status,.conclusion]|join("|")')
 test "$RESULT" = "$NAME|$EXPECTED|main|push|completed|success"
done
echo CI_GATE=PASS
sudo -v
git merge --ff-only "$EXPECTED"
sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- "$PWD" "$(id -un)" "$BASE" "$EXPECTED" <<'ROOT'
set -Eeuo pipefail
umask 077
REPO=$1 OPERATOR=$2 BASE=$3 EXPECTED=$4
P=deploy/rakurs/standalone
LIVE=/opt/rakurs/standalone
UNIT=rakurs-standalone.service
ACCURACY_TIMER=rakurs-mppt-accuracy.timer
ACCURACY_UNIT=rakurs-mppt-accuracy.service
DOMAIN=rakurs.zakryttya.org.ua
FILES=(site_measurement.py paired_snapshot.py battery_planning.py weather_status.py)
WORK=$(mktemp -d /opt/.rakurs-g4-integrated.XXXXXXXX)
BACKUP=$(mktemp -d /var/backups/rakurs-g4-integrated.XXXXXXXX)
ARMED=0 COMMITTED=0 TIMER_STOPPED=0
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
identity(){ systemctl show rakurs-poller.service rakurs-decoder.service nginx.service -p Id -p MainPID -p ExecMainStartTimestampMonotonic; }
http(){ curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 5 -sS -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/status"; }
ready(){ local code; for i in {1..12}; do code=$(http || true); if [[ "$code" == "$HTTP_BASE" ]] && systemctl is-active --quiet "$UNIT"; then return 0; fi; sleep 1; done; return 1; }
finish(){
 local rc=$?
 trap - EXIT
 set +e
 if (( ARMED && ! COMMITTED )); then
   systemctl stop "$UNIT"
   for f in "${FILES[@]}"; do cp -p "$BACKUP/$f" "$LIVE/.$f.rollback" && mv -fT "$LIVE/.$f.rollback" "$LIVE/$f" || rc=1; done
   systemctl start "$UNIT" && ready && echo G4_ROLLBACK_HTTP=PASS || { echo G4_ROLLBACK_HTTP=FAIL; rc=1; }
 fi
 if (( TIMER_STOPPED )); then systemctl start "$ACCURACY_TIMER" || rc=1; fi
 rm -rf -- "$WORK"
 echo "BACKUP=$BACKUP"
 exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
for f in "${FILES[@]}"; do
 test -f "$LIVE/$f" && test ! -L "$LIVE/$f"
 test "$(stat -c %h "$LIVE/$f")" = 1
 gituser show "$BASE:$P/$f" | cmp - "$LIVE/$f"
 cp -p "$LIVE/$f" "$BACKUP/$f"
 gituser show "$EXPECTED:$P/$f" > "$WORK/$f"
done
/var/lib/rakurs/.venv/bin/python -c 'import ast,sys;[ast.parse(open(p).read()) for p in sys.argv[1:]]' "$WORK/"*.py
systemctl is-active --quiet "$UNIT"
systemctl is-active --quiet "$ACCURACY_TIMER"
BEFORE=$(identity)
HTTP_BASE=$(http)
case "$HTTP_BASE" in 303|401) ;; *) exit 1;; esac
systemctl stop "$ACCURACY_TIMER"
TIMER_STOPPED=1
test "$(systemctl show "$ACCURACY_UNIT" -p ActiveState --value)" = inactive
ARMED=1
systemctl stop "$UNIT"
for f in "${FILES[@]}"; do
 temp=$(mktemp "$LIVE/.g4.XXXXXXXX")
 install -o "$(stat -c %u "$BACKUP/$f")" -g "$(stat -c %g "$BACKUP/$f")" -m "$(stat -c %a "$BACKUP/$f")" "$WORK/$f" "$temp"
 mv -fT "$temp" "$LIVE/$f"
 cmp "$WORK/$f" "$LIVE/$f"
done
systemctl start "$UNIT"
ready
runuser -u rakurs -- env PYTHONPATH=/opt/rakurs PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 25s /var/lib/rakurs/.venv/bin/python -B - <<'PY'
from standalone import app as web,site_measurement as sm,pv_profile as pv,weather_status as ws
from standalone.paired_snapshot import load_live_paired_snapshot
from standalone.battery_planning import plan
from datetime import datetime,timedelta
import json
with web.app.app_context():
    db=web.conn()
    with db.cursor() as c:c.execute("SET SESSION MAX_EXECUTION_TIME=3000")
    try:
        with db.cursor() as c:c.execute("START TRANSACTION READ ONLY")
        devices=web.parallel_registered_devices()
    finally:db.rollback()
    def query(sql,args=()):
        if not sql.startswith("SELECT "):raise ValueError("Expected SELECT")
        try:
            with db.cursor() as c:c.execute("START TRANSACTION READ ONLY")
            return web.rows(sql,args)
        finally:db.rollback()
    pair=load_live_paired_snapshot(query,devices,site_fields=True)
    topology=pv.load_topology()
    report=sm.build(pair,topology)
    assert report["state"]=="available" and pair["core_state"]=="available"
    assert {(t["slot"],t["mppt"]) for t in report["trackers"]}=={(1,1),(1,2),(2,1)}
    assert report["bms"]["source_slot"]==1 and len(report["pv_reconciliation"])==2
    print("G4_LIVE",json.dumps({"pv":report["pv_reconciliation"],"bms":report["bms"]["limits"],
           "grid":[d["grid_phase_voltage_observation"] for d in report["devices"]],
           "generator":report["generator_source"],"balance":report["balance"]},default=str))
r=ws.report()
print("G4_NASA_FIELD_TARGETS",json.dumps(r["nasa"]["fields"],default=str))
assert r["nasa"]["fields"] and all("target_utc" in f for f in r["nasa"]["fields"])
t=datetime(2026,12,12)
h=[{"start":t,"end":t+timedelta(hours=1),"load_kwh":2,"pv_kwh":3}]
p=dict(capacity_kwh=30.72,initial_soc=80,reserve_soc=20,charge_efficiency=.9,discharge_efficiency=.9,
       pv_dc_to_ac_efficiency=.95,grid_charge_kw=5,battery_charge_limit_kw=5,battery_discharge_limit_kw=5,
       charge_hours=0,load_factor=1,pv_input_scope="dc_pv_potential")
assert plan(h,p)["summary"]["energy_ledger_verified"]
print("G4_INTEGRATED_RUNTIME=PASS")
PY
test "$BEFORE" = "$(identity)"
systemctl start "$ACCURACY_TIMER"
systemctl is-active --quiet "$ACCURACY_TIMER"
TIMER_STOPPED=0
COMMITTED=1
echo G4_INTEGRATED_DEPLOY=PASS
echo COLLECTOR_DECODER_NGINX_UNCHANGED=PASS
echo MYSQL_WRITES=0
echo MODBUS_COMMANDS_SENT=0
echo PHYSICAL_G4_ACCEPTANCE=PENDING
ROOT
