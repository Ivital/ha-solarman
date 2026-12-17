#!/usr/bin/env bash
# V1058: exhaustive indexed archive-anchor screening, no production mutations.
# Optional Kyiv start/end dates (end exclusive). No Modbus access.
set -Eeuo pipefail
exec 2>&1
[[ $EUID == 0 && $# -le 2 ]]
runuser -u rakurs -- env \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 /var/lib/rakurs/.venv/bin/python -B -P -u - "$@" <<'PY'
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from bisect import bisect_left
import json, struct, sys, time
from standalone import app as web
from standalone.decoder_worker import FRAME_SQL, verified_frame, identity_for
from standalone.modbus_wire import verify_read
from standalone.verified_decode import parse_json, approved_identity_variants, binding_offsets

ANCHORS=(482,591,637,710,716)
GROUPS={482:"ride",591:"battery",637:"power",710:"reactive",716:"runtime"}
TARGET=set(range(482,494))|set(range(586,598))|set(range(627,638))|set(range(691,696))|set(range(710,719))
BATCH=64
def emit(label, **data):
    print(label,json.dumps(data,ensure_ascii=False,default=str,sort_keys=True),flush=True)
def s16(x): return x-65536 if x>=32768 else x
def s32(x): return x-4294967296 if x>=2147483648 else x
def pair(w,l,h): return s32(w[l]+(w[h]<<16))
def full(w,addresses): return all(a in w for a in addresses)
def placeholders(seq): return ",".join(["%s"]*len(seq))
def utc(dt): return dt.astimezone(timezone.utc).replace(tzinfo=None)
def words_from_wire(f):
    # Parse payload, then use production strict wire validation.
    response=bytes(f["response_bytes"])
    count=f["requested_count"]
    if f["transport"] in ("rs485","gateway"):
        payload=response[3:-2]
    elif f["transport"]=="modbus-tcp":
        payload=response[9:]
    else:
        raise ValueError("Unsupported transport")
    if len(payload)!=2*count:
        raise ValueError("Payload length mismatch")
    words=list(struct.unpack(">"+str(count)+"H",payload))
    verify_read(transport=f["transport"],slave=f["slave_id"],fc=f["function_code"],
        address=f["start_address"],count=count,status=f["status"],
        request=bytes(f["request_bytes"]),response=response,words=words,bits=[],
        wire_format="rtu" if f["transport"]=="gateway" else None)
    return words

zone=ZoneInfo("Europe/Kyiv")
start=datetime.fromisoformat(sys.argv[1] if len(sys.argv)>1 else "2026-12-04").replace(tzinfo=zone)
requested_end=datetime.fromisoformat(sys.argv[2] if len(sys.argv)>2 else "2026-12-18").replace(tzinfo=zone)
end=min(requested_end,datetime.now(zone)-timedelta(seconds=60))
if not datetime(2026,12,4,tzinfo=zone)<=start<end<=datetime(2026,12,18,tzinfo=zone):
    raise ValueError("Requested period outside V1058 scope")
begin,stop=utc(start),utc(end)
started=time.monotonic()
totals=defaultdict(Counter)
ranges=defaultdict(dict)
ride=defaultdict(Counter)
last_runtime={}
runtime_changes=defaultdict(Counter)
known=defaultdict(dict)
known_addrs={}
sync=defaultdict(Counter)
def observe(d,k,x):
    if x is None:return
    r=ranges[d].setdefault(k,[x,x,0,0])
    r[0]=min(r[0],x);r[1]=max(r[1],x);r[2]+=1;r[3]+=int(x!=0)

def inspect(d,a,w,f,c):
    k=GROUPS[a];c[k+"_frames"]+=1
    if a==637:
        if not full(w, list(range(627,638))+list(range(691,696))):
            c["power_incomplete"]+=1;return
        p=pair(w,636,694);s=pair(w,637,695)
        phase=[pair(w,633+i,691+i) for i in range(3)]
        vi=sum(w[627+i]*abs(s16(w[630+i]))/1000 for i in range(3))
        c["power_complete"]+=1
        c["S_eq_P"]+=int(s==p);c["S_eq_abs_P"]+=int(s==abs(p))
        c["S_negative"]+=int(s<0);c["S_lt_abs_P"]+=int(s<abs(p))
        c["phase_P_sum_eq_P"]+=int(sum(phase)==p)
        c["UI_lt_abs_P_95pct"]+=int(vi<.95*abs(p))
        for lo,hi in zip(range(633,638),range(691,696)):
            c["high_"+str(hi)+"_sign_extension"]+=int(w[hi]==(65535 if w[lo]&32768 else 0))
            observe(d,"signed32_"+str(lo),pair(w,lo,hi))
        observe(d,"sum_UI_VA",round(vi,3))
    elif a==591:
        if not full(w,range(586,598)):
            c["battery_incomplete"]+=1;return
        v=w[587]/100;i1=s16(w[591])/100;i2=s16(w[594])/100;p=s16(w[590])
        e1=abs(p-v*i1);e2=abs(p-v*i2);es=abs(p-v*(i1+i2))
        c["battery_complete"]+=1
        for label,e in (("591",e1),("594",e2),("sum",es)):
            c["battery_abs_error_mW_"+label]+=round(1000*e)
            c["battery_error_le_50W_"+label]+=int(e<=50)
            c["battery_error_gt_200W_"+label]+=int(e>200)
            observe(d,"battery_abs_error_W_"+label,round(e,3))
        c["sum_better_591"]+=int(es<e1);c["sum_better_594"]+=int(es<e2)
        c["I2_nonzero_V2_zero"]+=int(i2!=0 and w[593]==0)
        c["I1_nonzero"]+=int(i1!=0);c["I2_nonzero"]+=int(i2!=0)
        observe(d,"I591_A",i1);observe(d,"I594_A",i2)
    elif a==710:
        for reg in range(710,716):
            if reg in w:
                observe(d,"raw_"+str(reg),w[reg]);observe(d,"signed16_"+str(reg),s16(w[reg]))
            else:c["missing_word_"+str(reg)]+=1
        if full(w,range(710,716)):
            c["reactive_complete"]+=1
            for lo,hi in ((710,711),(712,713),(714,715)):
                observe(d,"candidate_Q32_"+str(lo)+"_"+str(hi),pair(w,lo,hi))
            q=[s16(w[x]) for x in range(710,716)]
            c["Q_712_714_sum_eq_715"]+=int(sum(q[2:5])==q[5])
            c["Q_710_712_sum_eq_713"]+=int(sum(q[:3])==q[3])
            c["Q_all_zero"]+=int(not any(q))
    elif a==716:
        for reg in range(716,719):
            if reg in w:observe(d,"raw_"+str(reg),w[reg])
            else:c["missing_word_"+str(reg)]+=1
        ts=f["captured_at_utc"];v=w[716]
        old=last_runtime.get(d)
        if old and ts>=old[0] and v!=old[1]:
            elapsed=(ts-old[0]).total_seconds()
            delta=(v-old[1])%1000
            runtime_changes[d]["transitions"]+=1
            runtime_changes[d]["decreases"]+=int(v<old[1])
            runtime_changes[d]["one_hour_modulo_step"]+=int(delta==1)
            if v<old[1] or delta!=1:
                emit("V1058_RUNTIME_TRANSITION",device=d,before=old[1],after=v,
                    before_utc=old[0],after_utc=ts,seconds_since_previous_observation=elapsed,delta_mod_1000=delta)
        if old is None or ts>=old[0]:last_runtime[d]=(ts,v)
    elif a==482:
        ride[d][w[482]]+=1
        for reg in range(482,494):
            if reg in w:observe(d,"raw_"+str(reg),w[reg])
            else:c["missing_word_"+str(reg)]+=1
        # Document candidate bits only, not firmware approval.
        c["doc_LVRT_bit0"]+=int(bool(w[482]&1))
        c["doc_HVRT_bit1"]+=int(bool(w[482]&2))
        c["doc_zero_current_disable_bit8"]+=int(bool(w[482]&256))
        c["doc_unknown_bits_nonzero"]+=int(bool(w[482]&~259))

db=web.open_db()
try:
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=5000")
        cur.execute("SET SESSION TRANSACTION READ ONLY")
        cur.execute("START TRANSACTION READ ONLY")
        cur.execute("SELECT b.*,d.model,f.field_key,f.unit AS field_unit,s.signal_key FROM rakurs_decoder_bindings b JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number JOIN rakurs_parallel_members m ON m.device_id=d.id JOIN rakurs_modbus_fields f ON f.id=b.field_id LEFT JOIN rakurs_signals s ON s.id=b.signal_id WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' AND m.member_verified=1 AND m.transport_verified=1 ORDER BY b.device_id,b.field_id")
        for b in cur.fetchall():
            d=b["device_id"]
            if b["model"]!="SUN-20K-SG05LP3-EU-SM2":raise ValueError("Unexpected model")
            for identity in (parse_json(b["identity_words_json"]),*(x for x,_ in approved_identity_variants(b))):
                known[d][json.dumps(identity,sort_keys=True)]=identity
            addresses=[b["start_address"]+off for off in binding_offsets(b)]
            if b["function_code"]==3 and TARGET.intersection(addresses):
                emit("V1058_ACTIVE_BINDING",device=d,field=b["field_key"],signal=b["signal_key"],
                     addresses=addresses,unit=b["field_unit"],rule=parse_json(b["rule_json"]),
                     revision=b["mapping_revision"])
        db.rollback()
        if set(known)!={1,2}:raise ValueError("Unexpected physical pair")
        known_addrs={d:{int(k) for ident in known[d].values() for k in ident} for d in known}
        emit("V1058_SCOPE",start_utc=begin,end_utc_exclusive=stop,anchors=ANCHORS,
            mode="read_only",window_minutes=15,batch=BATCH,
            coverage="all good physical FC03 anchor rows in each completed window; wire checked for every frame; full raw row and firmware identity checked for first frame per anchor per device per window only",
            semantic_approval=False)
        t=begin
        while t<stop:
            until=min(t+timedelta(minutes=15),stop)
            window=defaultdict(Counter)
            stamps=defaultdict(list)
            for d in (1,2):
                cur.execute("START TRANSACTION READ ONLY")
                try:
                    hits=defaultdict(dict)
                    for a in ANCHORS:
                        cur.execute("SELECT frame_id,poll_id,observed_at_utc,raw_uint16 FROM rakurs_modbus_register_samples FORCE INDEX (ix_raw_register_device_time) WHERE device_id=%s AND function_code=3 AND register_address=%s AND observed_at_utc>=%s AND observed_at_utc<%s AND quality='good' AND ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') ORDER BY observed_at_utc,poll_id,frame_id",(d,a,t,until))
                        rows=cur.fetchall()
                        window[d]["anchor_"+str(a)+"_rows"]+=len(rows)
                        for row in rows:
                            fid=row["frame_id"]
                            if a in hits[fid]:raise ValueError("Duplicate anchor in frame")
                            hits[fid][a]=row
                    ids=sorted(hits,key=lambda fid:(next(iter(hits[fid].values()))["observed_at_utc"],fid))
                    sampled=set()
                    for i in range(0,len(ids),BATCH):
                        batch=ids[i:i+BATCH]
                        cur.execute(FRAME_SQL+"WHERE f.id IN ("+placeholders(batch)+")",tuple(batch))
                        by={f["frame_id"]:f for f in cur.fetchall()}
                        if set(by)!=set(batch):raise ValueError("Missing fingerprint/frame")
                        for fid in batch:
                            f=by[fid]
                            if f["device_id"]!=d or f["slave_id"]!=d or f["function_code"]!=3 or f["quality"]!="good" or f["status"]!="ok" or f["ingest_source"] not in ("rakurs_poll_worker","rakurs_full_scan"):
                                raise ValueError("Physical frame metadata mismatch")
                            words=words_from_wire(f)
                            w={f["start_address"]+j:v for j,v in enumerate(words)}
                            for a,row in hits[fid].items():
                                if w.get(a)!=row["raw_uint16"] or f["poll_id"]!=row["poll_id"] or f["captured_at_utc"]!=row["observed_at_utc"]:
                                    raise ValueError("Archive anchor disagrees with wire")
                            window[d]["distinct_wire_verified_frames"]+=1
                            need=set(hits[fid])-sampled
                            if need:
                                checked=verified_frame(cur,f)
                                if checked["words"]!=words:raise ValueError("Full raw mismatch")
                                ident=identity_for(cur,checked,known_addrs[d])
                                match=any(all(ident.get(k)==v for k,v in expected.items()) for expected in known[d].values())
                                for a in need:
                                    window[d]["identity_sample_match_"+str(a)]+=int(match)
                                    window[d]["identity_sample_unverified_"+str(a)]+=int(not match)
                                sampled.update(need)
                            for a in hits[fid]:
                                inspect(d,a,w,f,window[d])
                                stamps[d,a].append(f["captured_at_utc"])
                    for a in ANCHORS:
                        if window[d]["anchor_"+str(a)+"_rows"]!=window[d][GROUPS[a]+"_frames"]:
                            raise ValueError("Anchor accounting mismatch")
                finally:db.rollback()
                totals[d].update(window[d])
            # Nearest timestamp within the same window; no synthetic joined measurement.
            for a in ANCHORS:
                b=sorted(stamps[2,a])
                for ts in stamps[1,a]:
                    j=bisect_left(b,ts)
                    candidates=b[max(0,j-1):min(len(b),j+1)]
                    if not candidates:sync[a]["no_counterpart_in_window"]+=1;continue
                    lag=min(abs((x-ts).total_seconds()) for x in candidates)
                    sync[a]["compared"]+=1
                    for bound in (1,5,15,30):
                        sync[a]["within_"+str(bound)+"s"]+=int(lag<=bound)
                    sync[a]["max_lag_ms"]=max(sync[a]["max_lag_ms"],round(lag*1000))
            emit("V1058_WINDOW",start_utc=t,end_utc_exclusive=until,
                counts={d:dict(window[d]) for d in (1,2)},elapsed=round(time.monotonic()-started,1))
            t=until
            time.sleep(.03)
        for d in (1,2):
            n=totals[d]["battery_complete"]
            mae={k:round(totals[d]["battery_abs_error_mW_"+k]/(1000*n),3) if n else None for k in ("591","594","sum")}
            emit("V1058_DEVICE",device=d,counts=dict(totals[d]),ranges=ranges[d],
                 battery_mae_W=mae,runtime_changes=dict(runtime_changes[d]),ride_raw_values=dict(ride[d]))
        emit("V1058_SYNCHRONY",direction="device1 to nearest device2 within same 15-minute window; not a one-to-one match",counts={a:dict(sync[a]) for a in ANCHORS})
        emit("V1058_SUMMARY",start_utc=begin,end_utc_exclusive=stop,elapsed=round(time.monotonic()-started,2),
             full_anchor_scan=True,per_frame_firmware_identity=False,semantic_approval=False)
        print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nV1058_ARCHIVE_SCREEN=COMPLETE")
finally:
    db.close()
PY
