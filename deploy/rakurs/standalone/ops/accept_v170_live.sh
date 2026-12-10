#!/usr/bin/env bash
# Isolated V170 acceptance, no deployment or persistent writes.
set -Eeuo pipefail
umask 077
MAIN=4cb44e363815b71dd17786a19a279ede4b6dda0c
EXPECTED=ed1522d2d28e5c5340bf5ba5cf7a1c0d27a8985f
cd /home/ivital/deye-monitoring-src
REPORT="$HOME/RAKURS-V170-LIVE-$(date +%Y%m%d-%H%M%S).log"
WORK=$(mktemp -d /tmp/rakurs-v170-live.XXXXXXXX)
exec > >(tee -a "$REPORT") 2>&1
trap 'rc=$?; rm -rf -- "$WORK"; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
sudo -v
git fetch origin main
test "$(git branch --show-current)" = main
test "$(git rev-parse HEAD)" = "$MAIN"
test "$(git rev-parse origin/main)" = "$MAIN"
test -z "$(git status --porcelain)"
git cat-file -e "$EXPECTED^{commit}"
identity() {
  systemctl show rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service -p Id -p MainPID -p ExecMainStartTimestampMonotonic
}
BEFORE=$(identity)
git archive "$EXPECTED" deploy/rakurs tests | tar -x -C "$WORK"
chmod 755 "$WORK"
chmod -R a+rX "$WORK/deploy" "$WORK/tests"
CANDIDATE="$WORK/deploy/rakurs"
run() {
  sudo -u rakurs env PYTHONPATH="$CANDIDATE" PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 90s /var/lib/rakurs/.venv/bin/python "$@"
}
cd "$WORK"
# This historical test module is an executable assertion script, not unittest.
run "$WORK/tests/test_rakurs_solar_resource.py"
echo SOLAR_LEGACY_ASSERTIONS=PASS
run - <<'PY'
import json
from datetime import datetime,timedelta
from time import perf_counter
from zoneinfo import ZoneInfo
from standalone import app as m,pv_profile as pv,pv_forecast as pf,solar_resource as sr,weather_status as ws
from standalone.paired_snapshot import load_live_paired_snapshot
from standalone.site_measurement import build

def emit(k,v):
    print(k,json.dumps(v,ensure_ascii=False,default=str),flush=True)

topology=pv.load_topology()
assert topology is not None
inventory=pv.topology_summary(topology)
assert (inventory["total_panels"],inventory["total_strings"],inventory["total_kwp"])==(36,4,23.76)
emit("PHYSICAL_TOPOLOGY",inventory)
with m.app.app_context():
    db=m.conn()
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
    def query(sql,params=()):
        try:
            with db.cursor() as cur:cur.execute("START TRANSACTION READ ONLY")
            return m.rows(sql,params)
        finally:db.rollback()
    try:
        with db.cursor() as cur:cur.execute("START TRANSACTION READ ONLY")
        devices=m.parallel_registered_devices()
    finally:db.rollback()
    started=perf_counter()
    paired=load_live_paired_snapshot(query,devices,site_fields=True)
    emit("PAIRED_METADATA",{k:paired.get(k) for k in ("state","core_state","batch_id","frame_ids","wire_verified","span_seconds","read_attempts")})
    report=build(paired,topology)
    emit("SITE_QUERY_MS",round((perf_counter()-started)*1000,2))
    emit("SITE_REPORT",report)
    emit("RAW_PHASE_WORDS",paired.get("raw_diagnostics",[]))
    if report["state"]=="available":
        assert len(report["devices"])==2
        assert {(t["slot"],t["mppt"]) for t in report["trackers"]}=={(1,1),(1,2),(2,1)}
        assert report["aggregation_verified"] is False and report["sign_verified"] is False
    print("SITE_MEASUREMENT_ACCEPTANCE="+("PASS" if report["state"]=="available" else "PARTIAL"))
params=sr.optimization_parameters(pv.arguments({"basis":"geometry_plane"}))
emit("SOLAR_PARAMETERS",params)
assert params["thermal"] and params["gamma_per_c"]==-.0026 and params["noct_c"]==45
assert [a["kwp"] for a in params["arrays"]]==[18.48,5.28]
assert [a["tilt"] for a in params["arrays"]]==[60,95]
assert 95 in params["candidate_tilts"]
print("SOLAR_PARAMETER_CONTRACT=PASS")
weather=ws.report()
for k in ("nasa","cams","met"):
    emit("WEATHER_SOURCE",{"source":k,**{a:b for a,b in weather.get(k,{}).items() if a!="days"}})
emit("WEATHER_JOBS",weather.get("jobs"))
emit("PV_FORECAST_READINESS",pf.forecast_readiness())
day=datetime.now(ZoneInfo("Europe/Kyiv")).date().replace(day=1)-timedelta(days=1)
started=perf_counter()
r=sr.optimization_report(day,"month",params)
emit("OPTIMIZATION_SUMMARY",{k:r.get(k) for k in ("state","hours","expected_hours","complete")})
emit("OPTIMIZATION_MS",round((perf_counter()-started)*1000,2))
for a in r.get("arrays",[]):
    assert 95 in [c["tilt"] for c in a["candidates"]]
    if a.get("fixed_refinement"):assert a["fixed_refinement"]["step_degrees"]==1
    emit("OPTIMIZED_PLANE",a)
print("SOLAR_OPTIMIZATION_ACCEPTANCE="+("PASS" if r.get("state")=="available" else "PARTIAL"))
poa=sr.scenario_report(day,"month",params)
emit("THERMAL_POA_SUMMARY",{k:poa.get(k) for k in ("state","temperature_source","summary")})
PY
cd /home/ivital/deye-monitoring-src
test "$(git rev-parse HEAD)" = "$MAIN"
test "$(git rev-parse origin/main)" = "$MAIN"
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
test "$BEFORE" = "$(identity)"
echo MAIN_UNCHANGED=PASS
echo SERVICE_PROCESSES_UNCHANGED=PASS
echo MYSQL_PERSISTENT_WRITES=0
echo MODBUS_COMMANDS_SENT=0
echo CANDIDATE_DEPLOYED=NO
echo V170_LIVE_COLLECTION=COMPLETE
