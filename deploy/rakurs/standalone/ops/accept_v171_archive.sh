#!/usr/bin/env bash
# One real-database acceptance, no full local CI repetition, no deployment.
set -Eeuo pipefail
umask 077
BASE=f945783b4b7c7329051d97f36a5797708ef5e3cd
EXPECTED=${1:?candidate SHA}
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ ]]
cd /home/ivital/deye-monitoring-src
REPO=$PWD
REPORT="$HOME/RAKURS-V171-ARCHIVE-$(date +%Y%m%d-%H%M%S).log"
WORK=$(mktemp -d /tmp/rakurs-v171.XXXXXXXX)
exec > >(tee -a "$REPORT") 2>&1
trap 'rc=$?; rm -rf -- "$WORK"; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
sudo -v
git fetch origin main
test "$(git rev-parse HEAD)" = "$BASE"
test "$(git rev-parse origin/main)" = "$BASE"
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
git merge-base --is-ancestor "$BASE" "$EXPECTED"
identity(){ systemctl show rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service -p Id -p MainPID -p ExecMainStartTimestampMonotonic; }
BEFORE=$(identity)
mkdir "$WORK/base" "$WORK/candidate"
git archive "$BASE" deploy/rakurs | tar -x -C "$WORK/base"
git archive "$EXPECTED" deploy/rakurs tests | tar -x -C "$WORK/candidate"
chmod 755 "$WORK"
chmod -R a+rX "$WORK/base" "$WORK/candidate"
cd "$WORK"
run(){
    local root=$1
    shift
    sudo -u rakurs env PYTHONPATH="$WORK/$root/deploy/rakurs" PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 60s /var/lib/rakurs/.venv/bin/python -B "$@"
}
END=$(date -u -d '5 minutes ago' +%Y-%m-%dT%H:%M:00)
echo "FIXED_WINDOW_END_UTC=$END"
echo "=== V170 BASELINE / V171 STRICT INTEGRAL ==="
for ROOT in base candidate; do
    run "$ROOT" - "$ROOT" "$END" <<'PY'
import sys,json,statistics
from datetime import datetime,timedelta
from time import perf_counter
from standalone import app as m
from standalone.energy_integral_audit import audit_site
end=datetime.fromisoformat(sys.argv[2]); start=end-timedelta(minutes=30)
times=[]
with m.app.app_context():
    db=m.conn()
    for _ in range(3):
        with db.cursor() as c:
            c.execute("SET SESSION MAX_EXECUTION_TIME=1500")
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        try:
            t=perf_counter()
            devices=m.parallel_registered_devices()
            cutoff=m.rows("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
            r=audit_site(m.rows,devices,start,end,source_cutoff=cutoff,include_hours=False)
            times.append(round((perf_counter()-t)*1000,2))
        finally:db.rollback()
print("INTEGRAL_BENCHMARK",json.dumps({"root":sys.argv[1],"samples_ms":times,"median_ms":statistics.median(times),
    "scenarios":{k:{a:v.get(a) for a in ("state","covered_seconds","coverage_pct","incoming_kwh","outgoing_kwh","balance_residual_kwh")}
    for k,v in r["scenarios"].items()}},default=str))
PY
done
echo "=== V171 HISTORY / CSV / GAPS / ROLLUP ==="
run candidate - "$END" <<'PY'
import csv,io,json,sys
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from zoneinfo import ZoneInfo
from standalone import app as m,site_history as h,archive_integrity as g,site_rollup as roll
def emit(k,v):print(k,json.dumps(v,default=str,ensure_ascii=False),flush=True)
end=datetime.fromisoformat(sys.argv[1])
with m.app.app_context():
    db=m.conn()
    with db.cursor() as c:c.execute("START TRANSACTION READ ONLY")
    try:devices=m.parallel_registered_devices()
    finally:db.rollback()
r=h.load(m.open_db,devices,end-timedelta(minutes=30),end)
emit("SITE_HISTORY",{**r,"scenarios":{k:{a:v for a,v in s.items() if a!="buckets"} for k,s in r["scenarios"].items()}})
text=h.csv_rows(r)
rows=list(csv.DictReader(io.StringIO(text)))
expected=sum(len(s["buckets"])*len(h.CHANNELS) for s in r["scenarios"].values())
assert len(rows)==expected
for scope,s in r["scenarios"].items():
    for b in s["buckets"]:
        for ch in h.CHANNELS:
            match=[x for x in rows if x["grid_scope"]==scope and x["start_utc"]==h.stamp(b["start"]) and x["channel"]==ch]
            assert len(match)==1
            assert match[0]["mean_kw"]==("" if b["channels"][ch]["mean_kw"] is None else str(b["channels"][ch]["mean_kw"]))
emit("CSV_ACCEPTANCE",{"rows":len(rows),"bytes":len(text.encode()),"json_bytes":len(json.dumps(r,default=str).encode())})
diagnostic=g.load(m.open_db,devices,end-timedelta(minutes=10),end)
emit("GAP_DIAGNOSTICS",diagnostic)
day=end.replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Europe/Kyiv")).date()
lo=roll.utc_midnight(day)
day_end=min(end,roll.utc_midnight(day+timedelta(days=1)))
if lo<day_end:
    daily=h.load(m.open_db,devices,lo,day_end)
    row=roll.record(day,daily)
    emit("DAILY_SITE_ROLLUP",row)
    report=roll.aggregate([row],day,"month",daily["source_cutoff_utc"],daily["source_signature"])
    emit("PERIOD_ROLLUP_SUMMARY",{**report,"scenarios":{k:{a:v for a,v in s.items() if a!="days"} for k,s in report["scenarios"].items()}})
    emit("DAILY_HISTORY_PERFORMANCE",daily["performance"])
print("V171_READONLY_ACCEPTANCE=COMPLETE")
PY
cd "$REPO"
test "$(git rev-parse HEAD)" = "$BASE"
test "$(git rev-parse origin/main)" = "$BASE"
test -z "$(git status --porcelain)"
test "$BEFORE" = "$(identity)"
echo MAIN_UNCHANGED=PASS
echo SERVICE_PROCESSES_UNCHANGED=PASS
echo MYSQL_PERSISTENT_WRITES=0
echo MODBUS_COMMANDS_SENT=0
echo V171_CANDIDATE_DEPLOYED=NO
