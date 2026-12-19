"""One bounded lookup of the two rejected PF captures and installed latest policy.

No polling, no write, no repeated inventory. Flask handler is exercised in
process; this is not browser or authenticated HTTPS acceptance.
"""
import json
from decimal import Decimal
from datetime import datetime
from standalone import app as m, core_blueprint as core_routes
from standalone.verified_decode import parse_json, decode_words, rule_revision

CAPTURES = (
    (1,"2026-12-14 07:21:58.795541",1197852,1197612,"428b8810c252bf3d8c2ed5b79bac354b56ebd56d840213f1bc370185756cc1e2"),
    (2,"2026-12-14 07:21:59.306969",1197853,1197613,"c69e99f68a4c681dad118707abdf04b24030aece854e17d9a3eabd34816d204e"),
)


def emit(label, **data):
    print(label,json.dumps(data,default=str,ensure_ascii=False),flush=True)


def check(test,label):
    if not test:
        raise ValueError(label)


def main():
    matched=0
    with m.app.app_context():
        for slot,stamp,frame,poll,rev in CAPTURES:
            records=m.rows(
                "SELECT /*+ MAX_EXECUTION_TIME(1800) */ s.raw_registers_json,s.value_decimal,s.value_text,s.quality,"
                "b.rule_json,b.identity_words_json,b.serial_number,b.function_code,b.start_address,b.word_count,"
                "b.mapping_revision AS active_revision,e.mapping_revision,e.frame_id,e.poll_id "
                "FROM rakurs_modbus_fields f STRAIGHT_JOIN rakurs_modbus_field_samples s FORCE INDEX(PRIMARY) "
                "ON s.device_id=%s AND s.field_id=f.id AND s.observed_at_utc=%s "
                "STRAIGHT_JOIN rakurs_decoded_evidence e ON e.device_id=s.device_id AND e.field_id=s.field_id "
                "AND e.observed_at_utc=s.observed_at_utc "
                "LEFT JOIN rakurs_decoder_bindings b ON b.device_id=s.device_id AND b.field_id=s.field_id AND b.enabled=1 "
                "WHERE f.field_key='p3_0180' AND e.frame_id=%s AND e.poll_id=%s AND e.mapping_revision=%s LIMIT 2",
                (slot,datetime.fromisoformat(stamp),frame,poll,rev))
            if len(records)!=1:
                emit("PF_CAPTURE",slot=slot,frame_id=frame,state="missing_or_ambiguous")
                continue
            r=records[0]
            words=parse_json(r["raw_registers_json"])
            if not (isinstance(words,list) and len(words)==1 and type(words[0]) is int and 0<=words[0]<=65535):
                emit("PF_CAPTURE",slot=slot,frame_id=frame,state="invalid_stored_word")
                continue
            rule=parse_json(r["rule_json"])
            replay=None
            if (r["active_revision"]==rev and r["function_code"]==3 and r["start_address"]==621 and
                    isinstance(rule,dict) and rule_revision(rule,parse_json(r["identity_words_json"]),r["serial_number"],
                    r["function_code"],r["start_address"],r["word_count"])==rev):
                n,t,q=decode_words(words,rule)
                replay=(n==r["value_decimal"] and t==r["value_text"] and q==r["quality"])
            matched+=1
            emit("PF_CAPTURE",slot=slot,frame_id=frame,poll_id=poll,raw_word=words[0],
                raw_hex=f"0x{words[0]:04X}",stored_decimal=r["value_decimal"],stored_text=r["value_text"],
                quality=r["quality"],current_rule=rule if r["active_revision"]==rev else None,
                stored_word_replay_matches=replay,physical_pf_verified=False)
        for slot in (1,2):
            with m.app.test_request_context(f"/api/v1/latest?keys=grid_power_factor,battery_soh&device=deye_inverter_{slot}"):
                report=core_routes.latest().get_json()
            check(report["data_source"]=="mysql" and report["primary_device_id"]==slot,"source")
            for key,r in report["values"].items():
                v=Decimal(str(r["value_decimal"]))
                check(v.is_finite() and r["unit"]=="%" and r["quality"]=="good" and r["ingest_source"]=="rakurs_verified_decoder" and r["report_only"] is True,key)
                if key=="grid_power_factor":
                    check(-100<=v<=100 and r["physical_pf_verified"] is False and r["source_field"]=="p3_0180",key)
                elif key=="battery_soh":
                    check(0<v<=100 and r["system_soh_verified"] is False and r["capacity_weighted_soh_verified"] is False,key)
                else:
                    raise ValueError(key)
            emit("MEASUREMENT_POLICY",slot=slot,pf=report["values"].get("grid_power_factor"),
                soh=report["values"].get("battery_soh"),handler="installed_in_process")
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("PF_FIXED_CAPTURE_MATCHES="+str(matched)+"/2")
    print("V166_MEASUREMENT_POLICY_LIVE=PASS G7=OPEN")


if __name__=="__main__":
    main()
