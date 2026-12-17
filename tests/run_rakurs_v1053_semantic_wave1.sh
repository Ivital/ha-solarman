#!/usr/bin/env bash
# V105.3 document candidates only, no production writes or approval.
set -Eeuo pipefail
exec 2>&1
[[ $EUID == 0 && $# == 0 ]]
runuser -u rakurs -- env \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 /var/lib/rakurs/.venv/bin/python -B -P -u - <<'PY'
import json,time
from collections import Counter,defaultdict
from decimal import Decimal
from datetime import datetime,timezone
from standalone import app as web
from standalone.decoder_worker import FRAME_SQL,verified_frame,identity_for
from standalone.verified_decode import decode_words,parse_json,binding_offsets,approved_identity_variants
# Source: operator-provided MODBUS RTU V105.3 2024-07-10 DOCX.
# Names and units here are candidate interpretations, not confirmed firmware semantics.
C={}
def numeric(a,name,unit,scale,low,high,group):
    scale=Decimal(str(scale))
    C[a]=(name,unit,dict(mode="numeric",signed=False,scale=str(scale),
        minimum=str(Decimal(low)*scale),maximum=str(Decimal(high)*scale)),group)
def mask(a,name,labels,group):
    C[a]=(name,None,dict(mode="bitmask",lookup={str(k):v for k,v in labels.items()}),group)
numeric(75,"V(W) response time","s",".1",0,1200,"settings")
numeric(76,"V(Q) response time","s",".1",0,1200,"settings")
numeric(79,"Apparent power regulation","%",".1",0,1200,"settings")
numeric(192,"Smart load open delay","min","1",1,120,"settings")
numeric(209,"UPS delay","s","1",0,65535,"settings")
mask(310,"Solar/Wind input enable",{0:"Solar1",1:"Solar2"},"wind_settings")
for a in range(311,323):numeric(a,"Wind voltage point "+str(a-310),"V",".1",500,5000,"wind_settings")
for a in range(323,335):numeric(a,"Wind current point "+str(a-322),"A",".1",0,200,"wind_settings")
mask(336,"Parallel-1",{0:"Parallel enable",1:"Master",8:"Phase code bit 0",9:"Phase code bit 1",10:"Modbus SN bit 0",11:"Modbus SN bit 1",12:"Modbus SN bit 2",13:"Modbus SN bit 3",14:"Modbus SN bit 4",15:"Modbus SN bit 5"},"parallel_settings")
mask(344,"Grid information source",{0:"Meter selected",1:"Extra meter2 enable"},"grid_settings")
for a,name in enumerate(["Reconnect voltage max","Reconnect voltage min","Reconnect frequency max","Reconnect frequency min",
 "Overvoltage trip 1","Overvoltage trip 2","Undervoltage trip 1","Undervoltage trip 2",
 "Overfrequency trip 1","Overfrequency trip 2","Underfrequency trip 1","Underfrequency trip 2","Long overvoltage trip"],350):
    hz=a in (352,353,358,359,360,361)
    numeric(a,name,"Hz" if hz else "V",".01" if hz else ".1",0,10000,"grid_protection")
for a,name in [(363,"Volt-VAR lock in"),(364,"Volt-VAR lock out"),(480,"Watt-PF lock in"),(481,"Watt-PF lock out")]:
    numeric(a,name,"%Pn",".01",0,10000,"grid_curve_settings")
for a,name in enumerate(["Overvoltage 1","Overvoltage 2","Undervoltage 1","Undervoltage 2",
 "Overfrequency 1","Overfrequency 2","Underfrequency 1","Underfrequency 2"],417):
    numeric(a,name+" delay","s",".1",1,6000,"grid_protection")
mask(482,"L_HVRT_EN",{0:"LVRT enable",1:"HVRT enable",8:"ZeroCurrent disable"},"ride_through_settings")
for a,name in enumerate(["LVRT1","LVRT2","HVRT1","HVRT2","HVRT3"],483):
    numeric(a,name,"%",".01",0,10000,"ride_through_settings")
for a,name in enumerate(["LVRT1 time","LVRT2 time","HVRT1 time","HVRT2 time","HVRT3 time"],488):
    numeric(a,name,"s",".01",0,32768,"ride_through_settings")
# 544 has inconsistent unit in source; only bit layout candidate, never numeric temperature.
mask(544,"DRMs_Data",{i:"DRM"+str(i) for i in range(9)},"diagnostic_review")
mask(548,"Communication board failure",{0:"Flash error",1:"Time error",2:"EEPROM error"},"diagnostic")
mask(549,"MCU test flags",{0:"Arc communication flag",1:"Parallel CAN communication",2:"Outside fan FG",3:"Inside fan FG",4:"Meter FG",5:"Arc trigger"},"diagnostic_review")
mask(550,"LCD test flags",{8:"Lithium RS485 flag",9:"Lithium CAN flag",10:"Key flag",11:"LCD interrupt flag"},"diagnostic_review")
numeric(716,"DSP board running time","h","1",0,65535,"diagnostic_review")
numeric(717,"LCD board running time","h","1",0,65535,"diagnostic_review")
def emit(label,**kw):print(label,json.dumps(kw,ensure_ascii=False,default=str),flush=True)
db=web.open_db()
started=time.monotonic()
stats=Counter()
try:
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=1500")
        cur.execute("START TRANSACTION READ ONLY")
        cur.execute("SELECT b.*,d.model FROM rakurs_decoder_bindings b JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number JOIN rakurs_parallel_members m ON m.device_id=d.id WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' AND m.member_verified=1 AND m.transport_verified=1 ORDER BY b.device_id,b.field_id")
        bindings=cur.fetchall()
        db.rollback()
        by=defaultdict(list)
        for b in bindings:by[b["device_id"]].append(b)
        if set(by)!={1,2} or any(b["model"]!="SUN-20K-SG05LP3-EU-SM2" for b in bindings):raise ValueError("Unexpected physical pair")
        emit("WAVE1_SCOPE",candidate_addresses=len(C),candidate_device_fields=2*len(C),source="V105.3 document only; not automatic approval",mode="read_only")
        for did in (1,2):
            active={b["start_address"]+off for b in by[did] if b["function_code"]==3 for off in binding_offsets(b)}
            ident_sets={}
            for b in by[did]:
                for ident in (parse_json(b["identity_words_json"]),*(x for x,_ in approved_identity_variants(b))):
                    # Same installed identity is evidence of device/firmware, not approval of new semantics.
                    ident_sets[json.dumps(ident,sort_keys=True)]=ident
            frames={}
            identities={}
            for a,(name,unit,rule,group) in sorted(C.items()):
                if time.monotonic()-started>180:raise RuntimeError("180 second review budget exceeded")
                state="not_observed";v=None;raw=None;frame=None;detail=None;identity_match=False
                if a in active:
                    state="already_bound"
                else:
                    cur.execute("START TRANSACTION READ ONLY")
                    try:
                        cur.execute("SELECT frame_id,raw_uint16 FROM rakurs_modbus_register_samples FORCE INDEX (ix_raw_register_device_time) WHERE device_id=%s AND function_code=3 AND register_address=%s AND quality='good' AND ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') ORDER BY observed_at_utc DESC,poll_id DESC,frame_id DESC LIMIT 1",(did,a))
                        row=cur.fetchone()
                        if row:
                            fid=row["frame_id"]
                            if fid not in frames:
                                cur.execute(FRAME_SQL+"WHERE f.id=%s",(fid,))
                                f=cur.fetchone()
                                if not f or f["device_id"]!=did or f["slave_id"]!=did:raise ValueError("Frame physical identity mismatch")
                                frames[fid]=verified_frame(cur,f)
                            frame=frames[fid]
                            raw=frame["words"][a-frame["start_address"]]
                            if raw!=row["raw_uint16"]:raise ValueError("Raw lookup mismatch")
                            if fid not in identities:
                                addrs={int(k) for identity in ident_sets.values() for k in identity}
                                identity=identity_for(cur,frame,addrs)
                                identities[fid]=any(all(identity.get(k)==val for k,val in expected.items()) for expected in ident_sets.values())
                            identity_match=identities[fid]
                            number,value,quality=decode_words([raw],rule)
                            v=number if number is not None else value
                            state="document_candidate" if quality=="good" and identity_match else ("identity_unverified" if quality=="good" else quality)
                            if a==336:detail=dict(parallel_enabled=bool(raw&1),master=bool(raw&2),phase_code=(raw>>8)&3,modbus_sn=(raw>>10)&63)
                            elif a==482:detail=dict(lvrt=bool(raw&1),hvrt=bool(raw&2),unknown_bits=raw&~259,zero_current_disable=bool(raw&256))
                    finally:db.rollback()
                stats[state]+=1
                emit("WAVE1_FIELD",device=did,address=a,field_key="v1053_"+str(a).zfill(4),name=name,unit=unit,group=group,
                     raw=raw,candidate_value=v,state=state,identity_matches_existing=identity_match,frame_id=frame["frame_id"] if frame else None,
                     at_utc=frame["captured_at_utc"] if frame else None,rule=rule,detail=detail,
                     note="No semantic approval, no signal publication")
            emit("WAVE1_DEVICE",device=did,verified_frames=len(frames))
        emit("WAVE1_SUMMARY",counts=dict(stats),reviewed=sum(stats.values()),expected=2*len(C),elapsed=round(time.monotonic()-started,2))
        print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nWAVE1_REVIEW=COMPLETE")
finally:db.close()
PY
