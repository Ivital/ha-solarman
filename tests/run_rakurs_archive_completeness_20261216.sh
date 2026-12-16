#!/usr/bin/env bash
# Read-only archive audit. No deployment, no SQL writes, no Modbus requests.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 2 && -f "$1" && -f "$2" ]]
printf '%s  %s\n' \
  '0a653ac91a81c9e534daa982d238dcd6b2a082d9465d9d12ea3baf762a63c643' "$1" \
  '1ec9eb3b2e1715743bfb514cd8f1d8078bd19c87257343e7935572a29f481487' "$2" | sha256sum -c -
runuser -u rakurs -- env \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 /var/lib/rakurs/.venv/bin/python -B -P -u - 3<"$1" 4<"$2" <<'PY'
import json, os, traceback
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from zoneinfo import ZoneInfo
from standalone import app as web
from standalone.site_history import load, SCOPES
from standalone.energy_period_rollup import utc_midnight
from standalone.verified_decode import approved_mapping_revisions

ZONE = ZoneInfo("Europe/Kyiv")
FIRST = date(2026,12,4)
errors = []
def emit(tag, **values):
    print(tag, json.dumps(values, default=str, ensure_ascii=False), flush=True)
def local(t):
    return t.replace(tzinfo=timezone.utc).astimezone(ZONE).isoformat()
def dec(v):
    return None if v is None else D(str(v))
def read(cur, sql, args=()):
    if not sql.startswith("SELECT "):
        raise ValueError("SELECT only")
    cur.execute(sql,args)
    return cur.fetchall()
def begin(cur):
    cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
def read_keys(cur,table,col,keys,columns):
    keys=list(dict.fromkeys(keys))
    if not keys:return {}
    rows=read(cur,"SELECT "+columns+" FROM "+table+
              " WHERE (device_id,"+col+",observed_at_utc) IN ("+
              ",".join(["(%s,%s,%s)"]*len(keys))+")",
              tuple(v for k in keys for v in k))
    out={(r["device_id"],r[col],r["observed_at_utc"]):r for r in rows}
    if len(out)!=len(rows) or not set(out)<=set(keys):raise ValueError("Unexpected destination keys")
    return out
def good(row):
    return row is not None and row["quality"]=="good" and row["ingest_source"]=="rakurs_verified_decoder"

def verify_packages():
    db=web.open_db()
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
            begin(cur)
            binds={(b["device_id"],b["field_id"]):b for b in read(cur,
                "SELECT b.* FROM rakurs_decoder_bindings b WHERE b.enabled=1 AND b.device_id IN (1,2)")}
            revs={k:set(approved_mapping_revisions(b)) for k,b in binds.items()}
            db.rollback()
            for pack,fd,want,want_signals in (("A",3,43716,30002),("B",4,13439,9143)):
                totals=Counter(); mismatch=Counter(); by_signal=Counter(); seen=set()
                with os.fdopen(fd,encoding="utf-8") as file:
                    def rows():
                        for line in file:
                            x=json.loads(line)
                            x["at"]=datetime.fromisoformat(x["measured_at_utc"].replace("Z","+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
                            k=(x["device"],x["field_id"],x["at"])
                            if k in seen:raise ValueError("Duplicate package key")
                            seen.add(k)
                            yield x
                    from itertools import islice
                    source=rows()
                    while True:
                        part=list(islice(source,128))
                        if not part:break
                        fk=[(x["device"],x["field_id"],x["at"]) for x in part]
                        sk=[(x["device"],x["signal_id"],x["at"]) for x in part if x["signal_id"] is not None]
                        begin(cur)
                        fields=read_keys(cur,"rakurs_modbus_field_samples","field_id",fk,
                            "device_id,field_id,observed_at_utc,value_decimal,value_text,raw_registers_json,quality,ingest_source")
                        evidence=read_keys(cur,"rakurs_decoded_evidence","field_id",fk,
                            "device_id,field_id,observed_at_utc,frame_id,poll_id,signal_id,mapping_revision")
                        signals=read_keys(cur,"rakurs_samples","signal_id",sk,
                            "device_id,signal_id,observed_at_utc,value_decimal,quality,ingest_source")
                        db.rollback()
                        for x,k in zip(part,fk):
                            totals["fields"]+=1
                            sid=x["signal_id"]; rev=x["revision"] if pack=="A" else x["proposed_revision"]
                            f,e=fields.get(k),evidence.get(k)
                            s=signals.get((x["device"],sid,x["at"])) if sid is not None else None
                            reasons=[]
                            b=binds.get(k[:2])
                            if b is None or b["signal_id"]!=sid or rev not in revs.get(k[:2],set()):reasons.append("binding_or_revision")
                            if f is None:reasons.append("field_absent")
                            else:
                                if not good(f):reasons.append("field_quality_or_source")
                                if dec(f["value_decimal"])!=dec(x["value"]) or f["value_text"]!=x["text_value"]:reasons.append("field_value")
                                words=f["raw_registers_json"]
                                if isinstance(words,(str,bytes)):words=json.loads(words)
                                if words!=x["raw_words"]:reasons.append("raw_words")
                            if e is None:reasons.append("evidence_absent")
                            elif (e["frame_id"],e["poll_id"],e["signal_id"],e["mapping_revision"])!=(x["source_frame"],x["source_poll"],sid,rev):reasons.append("evidence_metadata")
                            if sid is not None:
                                totals["signals"]+=1
                                if not good(s) or dec(s["value_decimal"])!=dec(x["signal_value"]):reasons.append("signal_absent_quality_or_value")
                            if reasons:
                                totals["mismatched_fields"]+=1
                                mismatch.update(reasons)
                                by_signal[(x["device"],x.get("signal_key") or x["field_id"])]+=1
                                if totals["mismatched_fields"]<=50:emit("PACKAGE_MISMATCH",package=pack,device=x["device"],field=x["field_id"],signal=x.get("signal_key"),at=x["at"],reasons=reasons)
                            else:totals["exact_fields"]+=1
                        if totals["fields"]%8192==0:emit("PACKAGE_PROGRESS",package=pack,**totals)
                emit("PACKAGE_RESULT",package=pack,expected_fields=want,expected_signals=want_signals,totals=dict(totals),reasons=dict(mismatch),affected=[{"device":k[0],"key":k[1],"count":v} for k,v in by_signal.most_common()])
                if totals["fields"]!=want or totals["signals"]!=want_signals or totals["exact_fields"]!=want:errors.append("package_"+pack)
    finally:
        try:db.rollback()
        finally:db.close()

def api(handler,query):
    with web.app.test_request_context("/",query_string=query):
        result=handler().get_json()
        if not isinstance(result,dict):raise ValueError("Invalid report")
        return result

def audit_calendar():
    db=web.open_db()
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
            begin(cur)
            now=read(cur,"SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
            checkpoint=read(cur,"SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")[0]["last_poll_id"]
            db.rollback()
    finally:db.close()
    cutoff=now.replace(minute=now.minute//5*5,second=0,microsecond=0)
    today=cutoff.replace(tzinfo=timezone.utc).astimezone(ZONE).date()
    with web.app.app_context():devices=web.parallel_registered_devices()
    emit("AUDIT_SCOPE",first=local(utc_midnight(FIRST)),cutoff=local(cutoff),checkpoint=checkpoint)
    query={"date":today.isoformat(),"period":"month"}
    stored={scope:{} for scope in SCOPES}
    try:
        report=api(web.parallel_site_rollup,query)
        if report.get("cache")!="persisted_v2":raise ValueError("V2 rollup unavailable")
        for scope in SCOPES:
            stored[scope]={r["date"]:r for r in report["scenarios"][scope]["days"]}
        emit("V2_ROLLUP_DIRTY",days=report.get("replay_dirty_days"))
    except Exception as exc:
        errors.append("site_rollup_read");emit("AUDIT_ERROR",stage="site_rollup_read",error=repr(exc))
    try:
        r=api(web.battery_analytics,{**query,"rollup_only":"1"})
        for row in r.get("daily_rows",[]):
            if row["date"]>=FIRST.isoformat():
                emit("V1_ROLLUP_DAY",date=row["date"],state=row["state"],covered_seconds=row["covered_seconds"],elapsed_seconds=row["elapsed_seconds"])
        if r.get("state")=="unavailable":raise ValueError("V1 rollup unavailable")
    except Exception as exc:
        errors.append("energy_rollup_read");emit("AUDIT_ERROR",stage="energy_rollup_read",error=repr(exc))
    for method in ("branch-calendar-v1","site-counter-v1"):
        try:
            r=api(web.energy_balance,{**query,"method":method})
            emit("COUNTER_CALENDAR",method=method,state=r.get("state"),report_cache=r.get("report_cache"),
                 scenarios={k:{"state":v.get("state"),"summary":v.get("summary")} for k,v in r.get("scenarios",{}).items()})
        except Exception as exc:
            errors.append(method);emit("AUDIT_ERROR",stage=method,error=repr(exc))
    d=FIRST
    while d<=today:
        lo=utc_midnight(d);hi=min(utc_midnight(d+timedelta(days=1)),cutoff)
        if hi<=lo:break
        db=web.open_db()
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
                begin(cur)
                for slot in (1,2):
                    raw=read(cur,"SELECT TIMESTAMPDIFF(HOUR,%s,observed_at_utc) AS h,quality,"
                         "COUNT(*) AS n,MIN(observed_at_utc) AS first_at,MAX(observed_at_utc) AS last_at "
                         "FROM rakurs_modbus_poll_runs FORCE INDEX (ix_modbus_poll_device_time) "
                         "WHERE device_id=%s AND observed_at_utc>=%s AND observed_at_utc<%s "
                         "GROUP BY h,quality ORDER BY h,quality",(lo,slot,lo,hi))
                    emit("RAW_POLL_DAY",date=d,device=slot,hours=raw)
                db.rollback()
        except Exception as exc:
            errors.append("poll_"+str(d));emit("AUDIT_ERROR",stage="raw_polls",date=d,error=repr(exc))
        finally:db.close()
        totals=defaultdict(lambda:D(0)); checked=D(0); gaps=defaultdict(lambda:D(0))
        a=lo
        while a<hi:
            b=min(a+timedelta(hours=3),hi)
            try:
                r=load(web.open_db,devices,a,b,budget_seconds=20,use_materialized=False)
                if r["start"]!=a or r["end"]!=b:raise ValueError("Unexpected window")
                for scope in SCOPES:
                    s=r["scenarios"][scope];totals[scope]+=s["covered_seconds"]
                    for item in s["buckets"]:
                        missing=item["expected_seconds"]-item["covered_seconds"]
                        if missing:
                            h=item["start"].replace(minute=0,second=0,microsecond=0)
                            gaps[scope,h]+=missing
                checked+=D(str((b-a).total_seconds()))
                if r["scenarios"]["native_branch_sum"]["excluded_seconds"] or r["scenarios"]["master_external_ct"]["excluded_seconds"]:
                    emit("RAW_WINDOW_GAP",date=d,start=local(a),end=local(b),
                        coverage={k:r["scenarios"][k]["coverage_pct"] for k in SCOPES},sources=r.get("sources"))
            except Exception as exc:
                errors.append("raw_"+str(a));emit("AUDIT_ERROR",stage="raw_history",start=local(a),end=local(b),error=repr(exc))
            a=b
        for (scope,h),missing in sorted(gaps.items()):
            emit("GAP_HOUR",date=d,scope=scope,hour=local(h),missing_seconds=missing)
        elapsed=D(str((hi-lo).total_seconds()))
        for scope in SCOPES:
            row=stored[scope].get(str(d),{})
            old=dec(row.get("covered_seconds"))
            # The current day can have different cutoffs. Do not compare like with unlike.
            comparable=d<today and checked==elapsed and old is not None
            emit("DAILY_PARITY",date=d,scope=scope,elapsed_seconds=elapsed,checked_seconds=checked,
                 raw_covered_seconds=totals[scope],raw_missing_seconds=checked-totals[scope],
                 raw_unchecked_seconds=elapsed-checked,stored_state=row.get("state","not_returned"),
                 stored_covered_seconds=old,stored_elapsed_seconds=row.get("elapsed_seconds"),
                 stored_data_end_utc=row.get("data_end_utc"),
                 raw_minus_stored_seconds=totals[scope]-old if comparable else None)
        d+=timedelta(days=1)

for stage,fn in (("package_parity",verify_packages),("calendar",audit_calendar)):
    try:fn()
    except Exception as exc:
        errors.append(stage)
        emit("AUDIT_ERROR",stage=stage,error=repr(exc))
        traceback.print_exc()
emit("AUDIT_SUMMARY",errors=errors,mode="read_only",
     scope="exact_export_parity_and_raw_site_coverage_not_exhaustive_all_frame_inventory")
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
print("ARCHIVE_COMPLETENESS_AUDIT="+("INCOMPLETE" if errors else "COMPLETE"))
raise SystemExit(bool(errors))
PY
