#!/usr/bin/env bash
# Read-only follow-up. Diagnose source-specific support gaps and frame evidence.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 0 ]]
runuser -u rakurs -- env \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 /var/lib/rakurs/.venv/bin/python -B -P -u - <<'PY'
import json, os
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from zoneinfo import ZoneInfo
from standalone import app as web
from standalone.energy_integral_audit import select_bindings, query_common_points, MAX_POWER_GAP, seconds
from standalone.energy_common_window import estimate_window
from standalone.verified_decode import approved_mapping_revisions, binding_span

ZONE=ZoneInfo("Europe/Kyiv")
def emit(tag,**kw):
    print(tag,json.dumps(kw,default=str,ensure_ascii=False),flush=True)
def utc(t):
    return datetime.fromisoformat(t).astimezone(timezone.utc).replace(tzinfo=None)
def local(t):
    return t.replace(tzinfo=timezone.utc).astimezone(ZONE).isoformat()
def query(sql,args=()):
    if not sql.startswith("SELECT "):raise ValueError("SELECT only")
    cur.execute(sql,args)
    return cur.fetchall()
def begin():
    cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
start=utc("2026-12-17T01:00:00+02:00")
hours={start+timedelta(hours=i):{} for i in range(2)}
coverage=defaultdict(lambda:D(0))
with web.app.app_context():devices=web.parallel_registered_devices()
db=web.open_db()
errors=[];summary=Counter()
try:
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        begin()
        cutoff=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        selected=select_bindings(query,devices,common_only=True,site_balance=True)
        db.rollback()
        native=tuple(k for k in selected if k[1]!="external_ct")
        external=tuple(k for k in selected if k[1]!="grid")
        assert len(native)==9 and len(external)==8
        # Count received polls, including failures, in the exact incident window.
        begin()
        for did in (1,2):
            a=utc("2026-12-17T01:40:00+02:00")
            z=utc("2026-12-17T02:10:00+02:00")
            data=query("SELECT p.observed_at_utc AS t,p.status,p.quality,f.status AS frame_status,f.start_address FROM rakurs_modbus_poll_runs p FORCE INDEX (ix_modbus_poll_device_time) LEFT JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id WHERE p.device_id=%s AND p.observed_at_utc >= %s AND p.observed_at_utc < %s ORDER BY p.observed_at_utc,p.id LIMIT 10001",(did,a,z))
            if len(data)>10000:raise ValueError("Poll limit")
            for i in range(30):
                l=a+timedelta(minutes=i);h=l+timedelta(minutes=1)
                part=[x for x in data if l<=x["t"]<h]
                emit("POLL_MINUTE",device=did,minute=local(l),frames=len(part),good=sum(x["frame_status"]=="ok" and x["quality"]=="good" and x["status"]=="complete" for x in part),groups=dict(Counter(str(x["start_address"]) for x in part)))
        db.rollback()
        for lo,expected in sorted(hours.items()):
            hi=lo+timedelta(hours=1)
            try:
                begin()
                streams={k:query_common_points(query,b,lo,hi,cutoff,strict_span=True) for k,b in selected.items()}
                times={k:[t for t,v in ps] for k,ps in streams.items()}
                def reason(k,a,b):
                    i=bisect_right(times[k],a)-1
                    ps=streams[k]
                    if not 0<=i<len(ps)-1:return "missing_bracket"
                    t,v=ps[i];u,w=ps[i+1]
                    if seconds(u-t)>MAX_POWER_GAP:return "sample_gap_gt_120s"
                    if not(v.is_finite() and w.is_finite()):return "rejected_sample_barrier"
                    if k[1] in ("pv","load") and min(v,w)<0:return "negative_nonnegative_channel"
                    if b>u:return "missing_bracket"
                    return None
                knots=sorted({lo,hi}|{t for ps in streams.values() for t,v in ps if lo<t<hi})
                unsupported=defaultdict(list)
                for scope,keys in (("native_branch_sum",native),("master_external_ct",external)):
                    reasons=defaultdict(lambda:D(0));total=D(0);parts=[]
                    for a,b in zip(knots,knots[1:]):
                        missing=tuple((k,reason(k,a,b)) for k in keys if reason(k,a,b))
                        if not missing:continue
                        dt=seconds(b-a);total+=dt
                        for k,why in missing:
                            reasons[k,why]+=dt
                            unsupported[k].append((a,b))
                        if parts and parts[-1][1]==a and parts[-1][2]==missing:
                            parts[-1]=(parts[-1][0],b,missing)
                        else:parts.append((a,b,missing))
                    reference=estimate_window(streams,lo,hi,site_grid=scope,net_only=True)["excluded_seconds"]
                    if reference!=total:raise ValueError("Gap classification disagrees with integration")
                    coverage[scope]+=total
                    emit("HOUR_CAUSE",hour=local(lo),scope=scope,missing_seconds=total,
                        previous_missing_seconds=expected.get(scope),
                        streams=[{"slot":k[0],"channel":k[1],"reason":why,"seconds":v} for (k,why),v in sorted(reasons.items())])
                    for a,b,missing in parts:
                        emit("GAP_INTERVAL",scope=scope,start=local(a),end=local(b),
                             seconds=seconds(b-a),sources=[{"slot":k[0],"channel":k[1],"reason":why} for k,why in missing])
                # Examine actual raw candidates for streams that contributed to a gap.
                # The poll time lookup is bounded; include adjacent brackets.
                for k,intervals in sorted(unsupported.items()):
                    binding=selected[k];did,ch=k;fid=binding["field_id"];sid=binding["signal_id"]
                    start=binding["start_address"];end=start+binding_span(binding)
                    revisions=set(approved_mapping_revisions(binding))
                    rows=query("SELECT f.id AS frame_id,p.id AS poll_id,f.captured_at_utc AS t,"
                        "f.status AS frame_status,p.status AS poll_status,p.quality AS poll_quality,"
                        "p.slave_id,p.transport,p.ingest_source AS poll_source,p.request_count,p.response_count,p.exception_count,"
                        "fp.poll_id AS fingerprint,e.frame_id AS evidence_frame,e.poll_id AS evidence_poll,"
                        "e.signal_id AS evidence_signal,e.mapping_revision,"
                        "s.field_id AS sample_field,s.quality AS sample_quality,s.ingest_source AS sample_source,"
                        "s.value_decimal AS field_value,m.signal_id AS sample_signal,m.quality AS signal_quality,"
                        "m.ingest_source AS signal_source "
                        "FROM rakurs_modbus_poll_runs p FORCE INDEX (ix_modbus_poll_device_time) "
                        "STRAIGHT_JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id "
                        "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                        "LEFT JOIN rakurs_decoded_evidence e ON e.device_id=f.device_id AND e.field_id=%s AND e.observed_at_utc=f.captured_at_utc "
                        "LEFT JOIN rakurs_modbus_field_samples s ON s.device_id=f.device_id AND s.field_id=%s AND s.observed_at_utc=f.captured_at_utc "
                        "LEFT JOIN rakurs_samples m ON m.device_id=f.device_id AND m.signal_id=%s AND m.observed_at_utc=f.captured_at_utc "
                        "WHERE p.device_id=%s AND p.observed_at_utc BETWEEN %s AND %s "
                        "AND f.captured_at_utc BETWEEN %s AND %s AND f.function_code=3 "
                        "AND f.start_address<=%s AND f.start_address+f.requested_count>=%s "
                        "ORDER BY f.captured_at_utc,f.id LIMIT 10001",
                        (fid,fid,sid,did,lo-timedelta(minutes=3),hi+timedelta(minutes=3),
                         lo-timedelta(seconds=120),hi+timedelta(seconds=120),start,end))
                    if len(rows)>10000:raise ValueError("Candidate row limit")
                    counts=Counter();examples=[]
                    def classify(r):
                        if r["frame_status"]!="ok":return "failed_frame"
                        if r["poll_quality"]!="good" or r["poll_status"]!="complete" or r["request_count"]!=r["response_count"] or not r["response_count"] or r["exception_count"]!=0:return "partial_or_failed_poll"
                        if r["fingerprint"] is None or r["slave_id"]!=did or r["transport"] not in ("gateway","modbus-tcp") or r["poll_source"] not in ("rakurs_full_scan","rakurs_poll_worker"):return "unverified_raw_metadata"
                        if r["evidence_frame"] is None:return "raw_candidate_without_evidence"
                        if (r["evidence_frame"],r["evidence_poll"],r["evidence_signal"])!=(r["frame_id"],r["poll_id"],sid) or r["mapping_revision"] not in revisions:return "evidence_mismatch"
                        if r["sample_field"] is None or r["sample_quality"]!="good" or r["sample_source"]!="rakurs_verified_decoder" or r["field_value"] is None:return "field_absent_or_rejected"
                        if sid is not None and (r["sample_signal"] is None or r["signal_quality"]!="good" or r["signal_source"]!="rakurs_verified_decoder"):return "signal_absent_or_rejected"
                        return "matching_metadata"
                    for row in rows:
                        if not any(a<=row["t"]<b for a,b in intervals):continue
                        state=classify(row);counts[state]+=1
                        if state!="matching_metadata" and len(examples)<25:
                            examples.append({"frame_id":row["frame_id"],"poll_id":row["poll_id"],"at":local(row["t"]),"state":state})
                    summary.update(counts)
                    emit("RAW_GAP_EVIDENCE",hour=local(lo),slot=did,channel=ch,field_id=fid,
                         counts=dict(counts),candidate_frames_in_hour_with_brackets=len(rows),examples=examples,
                         qualification="metadata_only_not_proof_of_decodability")
                db.rollback()
            except Exception as exc:
                db.rollback();errors.append(local(lo))
                emit("GAP_AUDIT_ERROR",hour=local(lo),error=repr(exc))
finally:
    db.close()
# Compare live graph buckets against the stricter V2 gap audit.
from standalone.common_power_history import load_history
from standalone.site_history import load as load_site
a=utc("2026-12-17T01:40:00+02:00")
z=utc("2026-12-17T02:10:00+02:00")
def graph(name,r):
    for b in r.get("buckets",[]):
        emit("GRAPH_BUCKET",source=name,start=local(b["start"]),end=local(b["end"]),
             state=b["state"],covered=b["covered_seconds"],expected=b["expected_seconds"],
             means={k:v["mean_kw"] for k,v in b["channels"].items()},
             aligned=b.get("aligned_values"),generator=b.get("generator_mean_kw"),
             origin=b.get("history_origin"))
    if not r.get("buckets"):raise ValueError("No graph buckets")
try:
    graph("V1_RAW",load_history(web.open_db,devices,a,z,aligned=True,utc_grid=True))
except Exception as exc:
    errors.append("v1_raw");emit("GRAPH_ERROR",source="V1_RAW",error=repr(exc))
for use in (False,True):
    try:
        r=load_site(web.open_db,devices,a,z,use_materialized=use)
        emit("GRAPH_ORIGIN",materialized_requested=use,origin=r.get("history_origin"),materialized_buckets=r.get("materialized_buckets"))
        for scope,v in r["scenarios"].items():
            graph(("V2_CACHE_" if use else "V2_RAW_")+scope,v)
    except Exception as exc:
        errors.append("v2_"+str(use));emit("GRAPH_ERROR",source="V2",error=repr(exc))
for scope in ("native_branch_sum","master_external_ct"):
    missing=coverage[scope]
    emit("DEC17_SITE_COVERAGE",scope=scope,complete=not errors,
         expected_seconds=7200,excluded_seconds=missing,
         covered_seconds=D(7200)-missing if not errors else None,
         coverage_pct=(D(7200)-missing)*100/D(7200) if not errors else None)
emit("GAP_AUDIT_SUMMARY",hours=len(hours),errors=errors,counts=dict(summary),mode="read_only")
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
print("GAP_ROOT_CAUSE_AUDIT="+("INCOMPLETE" if errors else "COMPLETE"))
raise SystemExit(bool(errors))
PY
