#!/usr/bin/env bash
# Read-only follow-up. Diagnose source-specific support gaps and frame evidence.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 1 && -f "$1" ]]
runuser -u rakurs -- env \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 /var/lib/rakurs/.venv/bin/python -B -P -u - 3<"$1" <<'PY'
import json, os
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from zoneinfo import ZoneInfo
from standalone import app as web
from standalone.energy_integral_audit import select_bindings, query_common_points, MAX_POWER_GAP, seconds
from standalone.energy_common_window import estimate_window
from standalone.verified_decode import approved_mapping_revisions, binding_span, parse_json, decode_binding, dashboard_value
from standalone.decoder_worker import FRAME_SQL, verified_frame, identity_for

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
hours={}
with os.fdopen(3,encoding="utf-8") as f:
    for line in f:
        if line.startswith("GAP_HOUR "):
            row=json.loads(line.split(" ",1)[1])
            if row["date"]>="2026-12-05" or row["hour"].startswith("2026-12-04T23:"):
                hours.setdefault(utc(row["hour"]),{})[row["scope"]]=D(row["missing_seconds"])
if not hours or len(hours)>100:raise ValueError("Unexpected diagnostic scope")
with web.app.app_context():devices=web.parallel_registered_devices()
db=web.open_db()
errors=[];summary=Counter();candidate_ids=defaultdict(set);failed_ids={}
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
        for lo,expected in sorted(hours.items()):
            hi=lo+timedelta(hours=1)
            try:
                begin()
                streams={k:query_common_points(query,b,lo,hi,cutoff,strict_span=True) for k,b in selected.items()}
                times={k:[t for t,v in ps] for k,ps in streams.items()}
                for k,ps in streams.items():
                    if k[1] in ("pv","load"):
                        for t,v in ps:
                            if lo<=t<hi and v.is_finite() and v<0:
                                emit("NEGATIVE_SOURCE_SAMPLE",hour=local(lo),slot=k[0],channel=k[1],field_id=selected[k]["field_id"],at=local(t),value_kw=v)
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
                        "f.status AS frame_status,OCTET_LENGTH(f.response_bytes) AS response_bytes,p.status AS poll_status,p.quality AS poll_quality,"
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
                        if state=="raw_candidate_without_evidence":candidate_ids[row["frame_id"]].add(fid)
                        if state=="failed_frame":failed_ids[row["frame_id"]]=(row["frame_status"],row["poll_status"],row["response_bytes"])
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
        # All candidates, not the capped examples in the previous log.
        emit("UNIQUE_FRAME_INVENTORY",candidate_frames=len(candidate_ids),candidate_site_fields=sum(map(len,candidate_ids.values())),
             failed_frames=len(failed_ids),failed_states=[{"frame_status":k[0],"poll_status":k[1],"response_bytes":k[2],"frames":n} for k,n in Counter(failed_ids.values()).items()])
        begin()
        bindings=query("SELECT b.*,f.field_key,f.unit AS field_unit,s.signal_key,s.unit AS signal_unit "
                       "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                       "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                       "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                       "JOIN rakurs_parallel_members m ON m.device_id=d.id "
                       "WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' "
                       "AND m.member_verified=1 AND m.transport_verified=1")
        checkpoint=query("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")[0]["last_poll_id"]
        db.rollback()
        assert bindings and len(bindings)<=1248
        qualification=Counter()
        for frame_id,site_fields in sorted(candidate_ids.items()):
            try:
                begin()
                rows=query(FRAME_SQL+"WHERE f.id=%s",(frame_id,))
                if len(rows)!=1:raise ValueError("Missing or ambiguous frame")
                frame=verified_frame(cur,rows[0])
                if frame["poll_id"]>checkpoint:raise ValueError("Beyond decoder checkpoint")
                did=frame["device_id"];at=frame["captured_at_utc"]
                candidates=[b for b in bindings if b["device_id"]==did and b["function_code"]==frame["function_code"]
                            and frame["start_address"]<=b["start_address"]
                            and b["start_address"]+binding_span(b)<=frame["start_address"]+frame["requested_count"]]
                if not site_fields<=set(b["field_id"] for b in candidates):raise ValueError("Site candidate binding absent")
                fids=tuple(b["field_id"] for b in candidates)
                sigids=tuple(b["signal_id"] for b in candidates if b["signal_id"] is not None)
                def occupied(table,col,ids):
                    if not ids:return set()
                    return {r[col] for r in query("SELECT "+col+" FROM "+table+" FORCE INDEX (PRIMARY)"
                            +" WHERE device_id=%s AND "+col+" IN ("+",".join(["%s"]*len(ids))+") AND observed_at_utc=%s",(did,*ids,at))}
                ef=occupied("rakurs_decoded_evidence","field_id",fids)
                ff=occupied("rakurs_modbus_field_samples","field_id",fids)
                ss=occupied("rakurs_samples","signal_id",sigids)
                pending=[b for b in candidates if b["field_id"] not in ef]
                addresses={int(k) for b in pending for k in parse_json(b["identity_words_json"])}
                identity=identity_for(cur,frame,addresses)
                states=Counter()
                for b in pending:
                    field=b["field_id"];sid=b["signal_id"]
                    if field in ff or (sid is not None and sid in ss):state="occupied_conflict"
                    else:
                        v=decode_binding(b,frame,identity)
                        if v is None:
                            state="identity_incomplete" if not addresses<=set(map(int,identity)) else "identity_or_rule_rejected"
                        elif v["state"]!="good":state="value_rejected"
                        else:
                            signal_value=dashboard_value(v["value_decimal"],b["field_unit"],b["signal_unit"]) if sid is not None else None
                            if signal_value is not None and (abs(signal_value)>=D("1000000000000000") or signal_value!=signal_value.quantize(D(".000000001"))):
                                state="signal_precision_rejected"
                            else:
                                state="strict_good_vacant"
                                emit("QUALIFIED_FIELD",frame_id=frame_id,poll_id=frame["poll_id"],device=did,field_id=field,
                                     signal_id=sid,signal_key=b["signal_key"],at=at,mapping_revision=v["mapping_revision"],
                                     value=v["value_decimal"],text_value=v["value_text"],raw_words=v["words"],
                                     signal_value=signal_value,site_candidate=field in site_fields)
                    states[state]+=1
                qualification.update(states)
                emit("FRAME_QUALIFICATION",frame_id=frame_id,device=did,at=local(at),binding_count=len(candidates),
                     existing_evidence_fields=len(ef),missing_evidence_fields=len(pending),
                     identity_addresses=len(addresses),observed_identity_addresses=len(identity),
                     states=dict(states),site_candidates=sorted(site_fields))
                db.rollback()
            except Exception as exc:
                db.rollback();errors.append("frame_"+str(frame_id))
                emit("FRAME_QUALIFICATION_ERROR",frame_id=frame_id,error=repr(exc))
        emit("QUALIFICATION_SUMMARY",frames=len(candidate_ids),states=dict(qualification),mode="read_only")
finally:
    db.close()
emit("GAP_AUDIT_SUMMARY",hours=len(hours),errors=errors,counts=dict(summary),mode="read_only")
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
print("GAP_QUALIFICATION_AUDIT="+("INCOMPLETE" if errors else "COMPLETE"))
raise SystemExit(bool(errors))
PY
