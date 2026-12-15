#!/usr/bin/env bash
# Read-only production-code acceptance. No deployment, hardware or DB writes.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 1 ]]
[[ "$1" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]
PID=$(systemctl show rakurs-standalone.service -p MainPID --value)
[[ "$PID" =~ ^[1-9][0-9]*$ ]]
ENV_ARGS=()
while IFS= read -r -d '' ENTRY; do
    case "$ENTRY" in
        RAKURS_DB_USER=*|RAKURS_DB_PASSWORD_FILE=*|RAKURS_MYSQL_*=*) ENV_ARGS+=("$ENTRY");;
    esac
done < "/proc/$PID/environ"
runuser -u rakurs -- env "${ENV_ARGS[@]}" PYTHONPATH=/opt/rakurs AUDIT_FIRST="$1" \
    /var/lib/rakurs/.venv/bin/python -B -u - <<'PY'
import json
import os
from collections import Counter,defaultdict
from datetime import date,datetime,time,timedelta,timezone
from decimal import Decimal as D
from time import monotonic
from zoneinfo import ZoneInfo
from pymysql.err import OperationalError

from standalone.app import open_db,parallel_registered_devices,profile_bounds
from standalone.counter_estimates import SITE_COUNTERS,load_estimates,complete
from standalone.counter_calendar import hourly_windows,site_counter_calendar
from standalone.counter_boundary_reader import read_day
from standalone.paired_snapshot import physical_pair

ZONE=ZoneInfo("Europe/Kyiv")
FIRST=date.fromisoformat(os.environ["AUDIT_FIRST"])
KEYS=tuple((slot,key) for slot in (1,2) for key in SITE_COUNTERS)
CONTROL=datetime(2026,12,14,17)
SCHEDULE_FIRST=date(2026,12,15)
FIELDS=("incoming_kwh","outgoing_kwh","residual_kwh")

def emit(event,**data):
    print(event,json.dumps(data,ensure_ascii=False,default=str),flush=True)

def snapshot(fn,limit=8):
    db=open_db()
    started=monotonic()
    try:
        with db.cursor() as c:
            c.execute("SET SESSION MAX_EXECUTION_TIME=1500")
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            def query(sql,args=()):
                if not sql.startswith("SELECT ") or monotonic()-started>limit:
                    raise TimeoutError("Read budget")
                c.execute(sql,args)
                return c.fetchall()
            return fn(query)
    finally:
        if db.open:
            db.close()

def inventory(query):
    cutoff=query("SELECT UTC_TIMESTAMP(6) AS cutoff")[0]["cutoff"]
    devices=parallel_registered_devices(query)
    assert physical_pair(devices) is not None
    return cutoff,devices

initial,devices=snapshot(inventory)
today=initial.replace(tzinfo=timezone.utc).astimezone(ZONE).date()
if not FIRST<=today or (today-FIRST).days>=31:
    raise ValueError("Expected at most 31 calendar days up to today")
emit("AUDIT_SCOPE",first=FIRST,last=today,start_utc=initial,slots=[d["slot_no"] for d in devices],
     source="installed_counter_modules",aggregation_verified=False)

def sumrows(rows):
    if not rows:
        return None
    result={k:sum((D(str(r["channels"][k])) for r in rows),D(0)) for k in SITE_COUNTERS}
    balance={k:sum((D(str(r["balance"][k])) for r in rows),D(0)) for k in FIELDS}
    assert balance["incoming_kwh"]-balance["outgoing_kwh"]==balance["residual_kwh"] or abs(
        balance["incoming_kwh"]-balance["outgoing_kwh"]-balance["residual_kwh"])<D("1e-18")
    return dict(channels=result,**balance)

def load_bounded(hours):
    # Keep production evidence checks and SQL limits intact. Subdivide only
    # timed-out ranges. Every chunk uses the installed reader with brackets.
    try:
        cutoff,results,errors=load_estimates(open_db,None,devices,KEYS,hours,site_counters=True)
        return [(hours,cutoff,results,errors,None)]
    except (OperationalError,TimeoutError) as exc:
        if isinstance(exc,OperationalError) and exc.args[0] not in (3024,2013):
            raise
        if len(hours)==1:
            return [(hours,initial,{}, {},str(exc)[:180])]
        mid=len(hours)//2
        emit("AUDIT_RANGE_SPLIT",start=hours[0][0],end=hours[-1][1],
             hours=len(hours),error=str(exc)[:180])
        return load_bounded(hours[:mid])+load_bounded(hours[mid:])

days={}
technical_errors=[]
all_history=[]
all_preferred=[]
control_ok=False
scheduled_hours=0
d=FIRST
while d<=today:
    t0=monotonic()
    daystr=d.isoformat()
    calendar=profile_bounds(datetime.combine(d,time.min),"day")
    hours=hourly_windows(calendar)
    try:
        parts=load_bounded(hours)
        cutoff=min(part[1] for part in parts)
        errors={}
        failed_hours=set()
        results={key:[] for key in KEYS}
        for chunk,stamp,values,chunk_errors,failure in parts:
            if failure or chunk_errors:
                for window in chunk:failed_hours.add(window[0])
                emit("AUDIT_CHUNK_ERROR",date=daystr,start=chunk[0][0],end=chunk[-1][1],
                     detail=failure,stream_errors=[dict(slot=k[0],key=k[1],reason=v) for k,v in chunk_errors.items()])
            for key in KEYS:
                readings=values.get(key)
                if readings is None or failure or chunk_errors:
                    readings=[dict(state="unavailable",value=None,covered_seconds=0,
                                   reasons=["query_failed_or_sample_limit"]) for _ in chunk]
                assert len(readings)==len(chunk)
                results[key].extend(readings)
        report=site_counter_calendar(calendar,cutoff,results,errors)
        scenario=report["scenarios"]["branch_sum"]
        rows=scenario["hours"]
        for row in rows:
            if row["start"] in failed_hours and row["end"]<=initial:
                row["state"]="unavailable"
        if failed_hours:
            technical_errors.append((daystr,"history_chunk_errors"))
        assert len(rows)==len(hours)
        for i,row in enumerate(rows):
            assert row["start"]==hours[i][0] and row["end"]==hours[i][1]
            if row["end"]>initial:
                continue
            missing=[]
            for slot,key in KEYS:
                item=results[slot,key][i]
                if not complete(item) or item["covered_seconds"]!=3600:
                    missing.append(dict(slot=slot,key=key,state=item["state"],
                        seconds=item["covered_seconds"],reasons=item.get("reasons",[])))
            if row["state"] in ("estimated","exact"):
                assert not missing and row["balance"] is not None and row["channels"] is not None
                all_history.append(row)
            emit("HISTORY_HOUR",date=daystr,start=row["start"],end=row["end"],
                 state=row["state"],channels=row["channels"],balance=row["balance"],missing=missing)
            if row["start"]==CONTROL:
                control_ok=(row["state"]=="estimated" and row["channels"] is not None and
                    all(D(str(row["channels"][k]))==D(v) for k,v in {
                        "grid_import_total":"7.8","load_energy_total":"2.3",
                        "battery_charge_total":"5.9","battery_discharge_total":"0.6"}.items()))
                emit("HISTORICAL_CONTROL",passed=control_ok,channels=row["channels"])
        elapsed=[r for r in rows if r["end"]<=initial]
        usable=[r for r in elapsed if r["state"] in ("estimated","exact")]
        assert len({r["start"] for r in usable})==len(usable)
        preferred={r["start"]:dict(r,source="historical_interpolation" if r["state"]=="estimated"
                                     else "historical_exact") for r in usable}
        emit("HISTORY_DAY",date=daystr,seconds=round(monotonic()-t0,3),elapsed=len(elapsed),
             matched=len(usable),states=dict(Counter(r["state"] for r in elapsed)),
             totals=sumrows(usable),errors=[dict(slot=k[0],key=k[1],reason=v) for k,v in errors.items()],
             cutoff=cutoff)

        # First scheduled acquisition was commissioned on December 15.
        # Compare two methods on the same closed calendar labels; never add them.
        if d>=SCHEDULE_FIRST:
            try:
                scheduled=snapshot(lambda q:read_day(q,devices,calendar[0][0],calendar[-1][1],initial))
                if "common_balance" not in scheduled:
                    raise ValueError("Scheduled ledger unavailable")
                common=scheduled["common_balance"]
                emit("SCHEDULE_DAY",date=daystr,state=scheduled["state"],
                     accepted=scheduled["accepted_boundaries"],rejected=scheduled["rejected_boundaries"],
                     summary=common["summary"])
                history_by_hour={r["start"]:r for r in elapsed}
                for span in common["spans"]:
                    emit("SCHEDULE_SPAN",date=daystr,**span)
                    # Audit-only precedence. No reconstruction of individual hours
                    # from a multi-hour delta and no hidden fallback over blocked
                    # or uncertain scheduled evidence.
                    if span["end"]>initial:
                        continue
                    covered=[t for t in preferred if span["start"]<=t<span["end"]]
                    if span["state"]!="continuity_supported" or span["allocation"]!="single_hour":
                        for t in covered:preferred.pop(t)
                        continue
                    b=span["balance"]
                    assert span["hours"]==1 and b is not None
                    want={k:b["channels"][k] for k in SITE_COUNTERS}
                    prior=history_by_hour.get(span["start"])
                    difference=None
                    if prior is not None and prior["channels"] is not None:
                        difference={k:D(str(want[k]))-D(str(prior["channels"][k])) for k in SITE_COUNTERS}
                    emit("SCHEDULE_COMPARISON",date=daystr,start=span["start"],
                         scheduled=want,historical=prior["channels"] if prior else None,
                         difference=difference)
                    preferred[span["start"]]=dict(start=span["start"],end=span["end"],
                        state="continuity_supported",source="scheduled_boundary",
                        channels=want,balance={k:b[k] for k in FIELDS})
                    scheduled_hours+=1
            except Exception as exc:
                technical_errors.append((daystr,"scheduled_read_failure"))
                emit("SCHEDULE_ERROR",date=daystr,error=type(exc).__name__,detail=str(exc)[:180])
                # Do not report preferred totals if the scheduled inventory failed.
                preferred={}
        final_rows=sorted(preferred.values(),key=lambda r:r["start"])
        all_preferred.extend(final_rows)
        days[daystr]=dict(elapsed=len(elapsed),historical=len(usable),selected=len(final_rows),
                          totals=sumrows(final_rows))
        emit("AUDIT_DAY_SELECTION",date=daystr,elapsed=len(elapsed),selected=len(final_rows),
             sources=dict(Counter(r["source"] for r in final_rows)),totals=sumrows(final_rows))
    except Exception as exc:
        technical_errors.append((daystr,"day_read_failure"))
        emit("AUDIT_DAY_ERROR",date=daystr,error=type(exc).__name__,detail=str(exc)[:180])
    d+=timedelta(days=1)

assert len({r["start"] for r in all_preferred})==len(all_preferred)
for period,fmt in (("month","%Y-%m"),("year","%Y")):
    groups=defaultdict(list)
    for r in all_preferred:
        label=r["start"].replace(tzinfo=timezone.utc).astimezone(ZONE).strftime(fmt)
        groups[label].append(r)
    for label,rows in sorted(groups.items()):
        emit("AUDIT_PERIOD_SUBTOTAL",period=period,label=label,scope="audited_date_range_only",
             selected_hours=len(rows),sources=dict(Counter(r["source"] for r in rows)),
             totals=sumrows(rows),full_calendar_total=False)
emit("AUDIT_SUMMARY",days=days,historical_hours=len(all_history),selected_hours=len(all_preferred),
     scheduled_hours=scheduled_hours,historical_control_pass=control_ok,errors=technical_errors,
     historical_subtotal=sumrows(all_history),selected_subtotal=sumrows(all_preferred),
     physical_aggregation_verified=False,production_period_API_tested=False)
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
ok=not technical_errors and (control_ok or not FIRST<=CONTROL.replace(tzinfo=timezone.utc).astimezone(ZONE).date()<=today)
print("CALENDAR_AUDIT="+("COMPLETE" if ok else "INCOMPLETE"))
if not ok:
    raise SystemExit(2)
PY
