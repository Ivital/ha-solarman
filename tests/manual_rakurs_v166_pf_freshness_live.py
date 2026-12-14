"""Bounded read-only trace of PF freshness against raw archive and decoder progress.

Run the installed optimized single-field path. No wire replay, writes, new
Modbus requests, checkpoint manipulation or service restart.
"""
import json
from datetime import timedelta
from decimal import Decimal
from time import monotonic
import pymysql
from standalone import app as m
from standalone.verified_decode import decode_words, parse_json
from standalone.archive_integrity import selected_words

def emit(tag, **data):
    print(tag,json.dumps(data,default=str,ensure_ascii=False),flush=True)

def main():
    failures=0
    for slot in (1,2):
        with m.app.app_context():
            db=m.conn()
            try:
                with db.cursor() as cur:
                    cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                now=m.one("SELECT UTC_TIMESTAMP(6) AS utc")["utc"]
                started=monotonic()
                pf=m.latest_modbus_fields(slot,field_key="p3_0180")
                if len(pf)!=1:
                    raise ValueError("Expected one PF field")
                r=pf[0]
                emit("PF_FIELD",slot=slot,value=r["value_decimal"],quality=r["quality"],
                    age_s=r["age_seconds"],observed_at_utc=r["observed_at_utc"],physical_verified=r["physical_verified"],
                    frame_id=r["evidence_frame_id"],poll_id=r["evidence_poll_id"],addresses=selected_words(r),
                    elapsed_ms=round((monotonic()-started)*1000,2))
                binding=m.rows("SELECT b.field_id,b.rule_json,b.mapping_revision FROM rakurs_decoder_bindings b "
                    "JOIN rakurs_modbus_fields f ON f.id=b.field_id WHERE b.device_id=%s AND f.field_key='p3_0180' "
                    "AND b.enabled=1 AND b.function_code=3 AND b.start_address=621 AND b.word_count=1 LIMIT 2",(slot,))
                if len(binding)!=1:
                    raise ValueError("Expected exact active PF rule")
                rule=parse_json(binding[0]["rule_json"])
                raw=m.rows("SELECT /*+ MAX_EXECUTION_TIME(2000) */ r.poll_id,r.frame_id,r.observed_at_utc,r.raw_uint16,r.quality,r.ingest_source "
                    "FROM rakurs_modbus_register_samples r WHERE r.device_id=%s AND r.function_code=3 "
                    "AND r.register_address=621 AND r.observed_at_utc BETWEEN %s AND %s "
                    "ORDER BY r.observed_at_utc DESC,r.poll_id DESC,r.frame_id DESC LIMIT 8",
                    (slot,now-timedelta(minutes=30),now))
                try:
                    progress=m.one("SELECT last_poll_id,updated_at_utc FROM rakurs_decoder_progress WHERE id=1")
                except pymysql.MySQLError as e:
                    if not e.args or e.args[0] not in (1142,1146):
                        raise
                    progress=None
                last=m.one("SELECT id FROM rakurs_modbus_poll_runs ORDER BY id DESC LIMIT 1")
                emit("PF_DECODER_PROGRESS",slot=slot,checkpoint=progress,
                    newest_archived_poll=last,checkpoint_available=progress is not None)
                for x in raw:
                    # Exact archived provenance and decoder output for this word.
                    proof=m.rows("SELECT /*+ MAX_EXECUTION_TIME(1000) */ f.status,p.status AS poll_status,p.quality AS poll_quality,"
                        "p.slave_id,p.request_count,p.response_count,p.exception_count,"
                        "fp.poll_id AS fingerprint_poll_id,s.value_decimal,s.quality AS sample_quality,"
                        "e.frame_id AS decoded_frame_id,e.mapping_revision AS decoded_revision "
                        "FROM rakurs_modbus_frames f JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
                        "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                        "LEFT JOIN rakurs_modbus_field_samples s FORCE INDEX (PRIMARY) ON s.device_id=f.device_id AND s.field_id=%s AND s.observed_at_utc=f.captured_at_utc "
                        "LEFT JOIN rakurs_decoded_evidence e FORCE INDEX (PRIMARY) ON e.device_id=s.device_id AND e.field_id=s.field_id AND e.observed_at_utc=s.observed_at_utc "
                        "WHERE f.id=%s AND f.poll_id=%s AND f.device_id=%s AND f.captured_at_utc=%s LIMIT 2",
                        (binding[0]["field_id"],x["frame_id"],x["poll_id"],slot,x["observed_at_utc"]))
                    n,t,q=decode_words([x["raw_uint16"]],rule) if type(x["raw_uint16"]) is int and 0<=x["raw_uint16"]<=65535 else (None,None,"invalid_word")
                    emit("PF_RAW",slot=slot,**x,age_s=(now-x["observed_at_utc"]).total_seconds(),
                        signed_rule_candidate=n,decode_state=q,archive_proof=proof,
                        checkpoint_passed=(x["poll_id"]<=progress["last_poll_id"]) if progress else None,
                        wire_replayed=False)
                # One same-range control field, not the complete catalog.
                core=m.latest_modbus_fields(slot,field_key="p3_0165")
                emit("PF_CORE_CONTROL",slot=slot,raw_count=len(raw),fields=[
                    {k:x.get(k) for k in ("field_key","value_decimal","age_seconds","observed_at_utc","physical_verified","evidence_poll_id")} for x in core])
                projected=m.physical_metadata_reports(slot,["grid_power_factor"]).get("grid_power_factor")
                emit("PF_PROJECTION",slot=slot,projection=projected,physical_pf_verified=False)
            except (pymysql.MySQLError,ValueError) as e:
                failures+=1
                emit("PF_TRACE_ERROR",slot=slot,error_type=type(e).__name__,code=e.args[0] if e.args else None)
            finally:
                if db.open:
                    db.rollback()
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("PF_FRESHNESS_TRACE="+("COMPLETE" if failures==0 else "PARTIAL")+" G7=OPEN")
    if failures:
        raise SystemExit(3)

if __name__=="__main__":
    main()
