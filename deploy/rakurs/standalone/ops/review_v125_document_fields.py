#!/usr/bin/env python3
"""V105.3 source-specific candidate decoding, read-only archive review.

These are not enabled bindings. Values are candidates, not physically
commissioned dashboard signals. No direct Modbus I/O or SQL writes.
Source: owner-supplied V105.3 2024-07-10, cited pages below.
"""
import json
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from standalone import app as web
from standalone.decoder_worker import FRAME_SQL, verified_frame

# key, page, exact addresses in low-to-high word order, mode, scale, unit
FIELDS=(
    ("switch_enable",10,(80,),"enum01","1",None),
    ("switch_status",39,(551,),"low_nibble01","1",None),
    ("bms_temperature",22,(217,),"bms_temp","0.1","°C"),
    ("generator_total_hours",37,(512,513),"u32","0.1","h"),
    ("generator_day_hours",38,(539,),"u16","0.1","h"),
    ("load_year_energy",39,(545,546),"u32","0.1","kWh"),
    ("communication_board_fault",39,(548,),"hex","1",None),
    ("mcu_test_flags",39,(549,),"hex","1",None),
    ("lcd_test_flags",39,(550,),"hex","1",None),
    ("ct_selftest_flags",42,(597,),"hex","1",None),
    ("grid_line_voltage_ca",42,(603,),"u16","0.1","V"),
    ("external_grid_apparent",43,(620,709),"s32","1","VA"),
    ("dsp_running_hours",50,(716,),"u16","1","h"),
    ("lcd_running_hours",50,(717,),"u16","1","h"),
)

def emit(tag,data):
    print(tag,json.dumps(data,default=str,ensure_ascii=False),flush=True)

def decode(mode,words,scale,context=None):
    if not words or any(type(x) is not int or not 0<=x<=65535 for x in words):
        return None,"invalid_words"
    if mode=="hex":
        return f"0x{words[0]:04X}","raw_bitmask_only"
    if mode in ("enum01","low_nibble01"):
        code=words[0] if mode=="enum01" else words[0]&15
        return (code,"candidate") if code in (0,1) else (None,"unknown_enum")
    if mode=="bms_temp":
        # Register 217 must come from the same frame as valid BMS SOC
        # and voltage; an all-zero report on the other inverter is absent.
        if context is None or not (0<=context[0]<=100 and 4000<=context[1]<=8000):
            return None,"bms_source_unavailable"
        value=Decimal(words[0])*Decimal(scale)-100
        return (value,"candidate") if -40<=value<=100 else (None,"out_of_range")
    if mode in ("u32","s32"):
        if len(words)!=2:return None,"wrong_width"
        number=words[0]+(words[1]<<16)
        if mode=="s32" and number>=2**31:number-=2**32
        if mode=="u32" and number==2**32-1:return None,"all_ones"
    elif mode=="u16":
        if words[0]==65535:return None,"all_ones"
        number=words[0]
    else:raise ValueError("Unknown candidate mode")
    value=Decimal(number)*Decimal(scale)
    if mode=="s32" and abs(value)>120000:return None,"out_of_range"
    return value,"candidate"

def main():
    with web.app.app_context():
        db=web.conn()
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION MAX_EXECUTION_TIME=5000")
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                cur.execute("SELECT UTC_TIMESTAMP(6) AS utc")
                hi=cur.fetchone()["utc"]
                lo=hi-timedelta(minutes=15)
                devices=web.parallel_registered_devices()
                assert len(devices)==2 and {d["slot_no"] for d in devices}=={1,2}
                emit("WINDOW",{"start":lo,"end":hi})
                for d in devices:
                    did,slot=d["id"],d["slot_no"]
                    cur.execute("SELECT f.id AS frame_id,f.start_address,f.requested_count,f.captured_at_utc "
                                "FROM rakurs_modbus_frames f FORCE INDEX (ix_modbus_frames_device_time) "
                                "JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
                                "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                                "WHERE f.device_id=%s AND p.slave_id=%s AND f.captured_at_utc>=%s "
                                "AND f.captured_at_utc<%s AND f.function_code=3 AND f.status='ok' "
                                "AND p.quality='good' AND p.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
                                "ORDER BY f.captured_at_utc DESC,f.id DESC LIMIT 3001",
                                (did,d["modbus_address"],lo,hi))
                    meta=list(cur.fetchall())
                    if len(meta)>3000:raise ValueError("Frame cap exceeded")
                    selected={}
                    for key,page,addresses,mode,scale,unit in FIELDS:
                        needed=addresses+(214,215) if mode=="bms_temp" else addresses
                        selected[key]=[r["frame_id"] for r in meta if r["start_address"]<=min(needed)
                                       and max(needed)<r["start_address"]+r["requested_count"]][:5]
                    frames={}
                    for fid in sorted({fid for ids in selected.values() for fid in ids}):
                        cur.execute(FRAME_SQL+"WHERE f.id=%s",(fid,))
                        row=cur.fetchone()
                        if not row or row["device_id"]!=did or row["slave_id"]!=d["modbus_address"]:
                            raise ValueError("Frame identity mismatch")
                        frames[fid]=verified_frame(cur,row)
                    cur.execute("SELECT f.field_key,b.start_address,b.word_count,b.rule_json,s.signal_key "
                                "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                                "LEFT JOIN rakurs_signals s ON s.id=b.signal_id WHERE b.device_id=%s AND b.enabled=1 AND b.function_code=3",(did,))
                    bindings=list(cur.fetchall())
                    for key,page,addresses,mode,scale,unit in FIELDS:
                        samples=[]
                        for fid in selected[key]:
                            f=frames[fid]
                            word=lambda a:f["words"][a-f["start_address"]]
                            words=[word(a) for a in addresses]
                            context=[word(214),word(215)] if mode=="bms_temp" else None
                            value,state=decode(mode,words,scale,context)
                            samples.append({"frame":fid,"at":f["captured_at_utc"],"raw":words,
                                            "context":context,"value":value,"state":state})
                        overlaps=[]
                        for b in bindings:
                            rule=b["rule_json"]
                            if isinstance(rule,(str,bytes)):rule=json.loads(rule)
                            offsets=rule.get("word_offsets",list(range(b["word_count"])))
                            if set(addresses)&{b["start_address"]+i for i in offsets}:
                                overlaps.append({"field":b["field_key"],"signal":b["signal_key"]})
                        emit("DOCUMENT_FIELD",{"slot":slot,"key":key,"source_page":page,
                             "addresses":addresses,"unit":unit,"samples":samples,
                             "existing_overlaps":overlaps,
                             "candidate_only":True})
                    emit("SLOT",{"slot":slot,"fields":len(FIELDS),"wire_verified_frames":len(frames)})
                print("RAKURS_V125_DOCUMENT_REVIEW=COMPLETE",flush=True)
        finally:
            db.rollback()

if __name__=="__main__":
    main()
