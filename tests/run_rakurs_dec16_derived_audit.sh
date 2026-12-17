#!/usr/bin/env bash
# Read-only Dec 16 audit of the actual report paths. No deploy or refresh.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 0 ]]
runuser -u rakurs -- env \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 RAKURS_REPORT_CACHE_FILE=/var/cache/rakurs-history/daily-reports.json \
 /var/lib/rakurs/.venv/bin/python -B -P -u - <<'PY'
import json
from datetime import datetime,timedelta
from collections import Counter,defaultdict
from standalone import app as web
from standalone.mppt_rollup import validate

DAY="2026-12-16"
Q={"date":DAY,"period":"day"}
LO=datetime(2026,12,15,22)
HI=LO+timedelta(days=1)
errors=[]
def emit(tag,**kw):
    print(tag,json.dumps(kw,default=str,ensure_ascii=False),flush=True)
def api(handler,q):
    with web.app.test_request_context("/",query_string=q):
        r=handler().get_json()
        if not isinstance(r,dict):raise ValueError("Invalid report")
        return r
def stage(name,fn):
    try:fn()
    except Exception as e:
        errors.append(name);emit("DEC16_AUDIT_ERROR",stage=name,error=repr(e))
def boundaries():
    r=api(web.energy_hour_boundaries,Q)
    emit("DEC16_COUNTER_BOUNDARIES",state=r.get("state"),reason=r.get("reason"),
         accepted=[x["boundary"] for x in r.get("accepted_boundaries",[])],
         rejected=r.get("rejected_boundaries",[]),common=r.get("common_balance",{}).get("summary"))
    for s in r.get("streams",[]):
        emit("DEC16_COUNTER_STREAM",slot=s["slot"],signal=s["signal_key"],
             summary=s["summary"],states=dict(Counter(h["state"] for h in s["hours"])),
             exceptions=[h for h in s["hours"] if h["state"]!="continuity_supported"])
    if r.get("state")=="unavailable":raise ValueError("Boundary reader unavailable")
def site():
    r=api(web.parallel_site_rollup,Q)
    emit("DEC16_SITE_STORED",state=r.get("state"),cache=r.get("cache"),dirty=r.get("replay_dirty_days"),
         scenarios={k:{"days":[x for x in v.get("days",[]) if x["date"]==DAY],"summary":v.get("summary")} for k,v in r.get("scenarios",{}).items()})
    if not r.get("scenarios"):raise ValueError("Site report unavailable")
def energy():
    r=api(web.battery_analytics,{**Q,"period":"month","rollup_only":"1"})
    rows=[x for x in r.get("daily_rows",[]) if x["date"]==DAY]
    emit("DEC16_ENERGY_STORED",state=r.get("state"),reason=r.get("reason"),rows=rows)
    if not rows:raise ValueError("Daily energy row absent or unavailable")
def calendar(method):
    r=api(web.energy_balance,{**Q,"method":method})
    emit("DEC16_CALENDAR",method=method,state=r.get("state"),reason=r.get("reason"),
         report_cache=r.get("report_cache"),summary=r.get("summary"),
         scenarios={k:{"state":v.get("state"),"summary":v.get("summary"),
                       "bucket_states":dict(Counter(str(b.get("state")) for b in v.get("buckets",[])))}
                    for k,v in r.get("scenarios",{}).items()},
         bucket_states=dict(Counter(str(b.get("state")) for b in r.get("buckets",[]))))
    if r.get("state")=="unavailable":raise ValueError("Calendar unavailable")
def mppt_store():
    db=web.open_db()
    try:
        with db.cursor() as c:
            c.execute("SET SESSION MAX_EXECUTION_TIME=3000")
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            c.execute("SELECT local_day,snapshot_utc,window_start_utc,window_end_utc,report_json FROM rakurs_mppt_daily_rollups_v1 WHERE local_day=%s",(DAY,))
            row=c.fetchone()
            if row is None:
                emit("DEC16_MPPT_STORED",state="missing");return
            report=json.loads(row.pop("report_json"))
            validate(report)
            emit("DEC16_MPPT_STORED",**row,common_hours=report["common_hours"],completed_hours=report["completed_hours"],
                 trackers=report["trackers"],missing_hours=[h for h in report["hours"] if h["common_kwh"] is None])
    finally:
        db.rollback();db.close()
def mppt_history():
    totals=defaultdict(Counter)
    for h in range(0,24,4):
        a=LO+timedelta(hours=h);b=a+timedelta(hours=4)
        r=api(web.parallel_mppt_history,{"start":a.isoformat()+"Z","end":b.isoformat()+"Z"})
        buckets=r.get("buckets",[])
        emit("DEC16_MPPT_WINDOW",start=a,end=b,state=r.get("state"),reason=r.get("reason"),buckets=len(buckets))
        if len(buckets)!=48 or not r.get("trackers"):raise ValueError("Incomplete MPPT history response")
        for bucket in buckets:
            for key,t in bucket["trackers"].items():
                totals[key][t["state"]]+=1
                if t["state"]!="recorded":emit("DEC16_MPPT_GAP",tracker=key,start=bucket["start"],end=bucket["end"])
    emit("DEC16_MPPT_HISTORY",trackers={k:dict(v) for k,v in totals.items()},expected_per_tracker=288)
for name,fn in (("boundaries",boundaries),("site",site),("energy",energy),
                ("branch_calendar",lambda:calendar("branch-calendar-v1")),
                ("site_calendar",lambda:calendar("site-counter-v1")),
                ("mppt_store",mppt_store),("mppt_history",mppt_history)):
    stage(name,fn)
emit("DEC16_DERIVED_AUDIT",errors=errors,mode="read_only")
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
print("DEC16_DERIVED_AUDIT="+("INCOMPLETE" if errors else "COMPLETE"))
raise SystemExit(bool(errors))
PY
