#!/usr/bin/env bash
# Stratified historical qualification; no database writes or Modbus I/O.
set -Eeuo pipefail
exec 2>&1
[[ $EUID == 0 && $# == 0 ]]
runuser -u rakurs -- env \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 /var/lib/rakurs/.venv/bin/python -B -P -u - <<'PY'
from collections import Counter,defaultdict
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
import json,time
from standalone import app as web
from standalone.decoder_worker import FRAME_SQL,verified_frame,identity_for
from standalone.verified_decode import parse_json,approved_identity_variants

def emit(label,**data):
    print(label,json.dumps(data,ensure_ascii=False,default=str),flush=True)

def signed(n,bits):
    return n-(1<<bits) if n & (1<<(bits-1)) else n

def word(f,a):
    k=a-f["start_address"]
    return f["words"][k] if 0<=k<len(f["words"]) else None

def group(f,aa):
    d={a:word(f,a) for a in aa}
    return d if all(v is not None for v in d.values()) else None

def pair(w,lo,hi):
    return w[lo]+(w[hi]<<16)

db=web.open_db()
start=time.monotonic()
stats=defaultdict(Counter)
ranges=defaultdict(dict)
def observe(did,key,n):
    if n is None:return
    a=ranges[did].setdefault(key,[n,n,0,0])
    a[0]=min(a[0],n);a[1]=max(a[1],n);a[2]+=1;a[3]+=int(n!=0)
def budget():
    if time.monotonic()-start>150:
        raise RuntimeError("Qualification time budget exceeded; partial sample")
try:
    zone=ZoneInfo("Europe/Kyiv")
    first=datetime(2026,12,4,tzinfo=zone)
    now=datetime.now(zone)
    last=min(now,datetime(2026,12,18,tzinfo=zone))
    stamps=[]
    while first+timedelta(minutes=20)<=last:
        stamps.append(first.astimezone(timezone.utc).replace(tzinfo=None))
        first+=timedelta(hours=6)
    anchors=(637,591,710,716,482)
    emit("V1057_SCOPE",sample_strategy="first successful frame within 20 minutes of each 6-hour Kyiv anchor; not exhaustive",
         anchors=anchors,windows=len(stamps),device_count=2,utc_start=stamps[0] if stamps else None,
         utc_last=stamps[-1] if stamps else None)
    with db.cursor() as c:
        c.execute("SET SESSION MAX_EXECUTION_TIME=1500")
        c.execute("START TRANSACTION READ ONLY")
        c.execute("SELECT b.*,d.model FROM rakurs_decoder_bindings b JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number JOIN rakurs_parallel_members m ON m.device_id=d.id WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' AND m.member_verified=1 AND m.transport_verified=1")
        known=defaultdict(dict)
        for b in c.fetchall():
            if b["model"]!="SUN-20K-SG05LP3-EU-SM2":raise ValueError("Unexpected device model")
            for identity in (parse_json(b["identity_words_json"]),*(x for x,_ in approved_identity_variants(b))):
                known[b["device_id"]][json.dumps(identity,sort_keys=True)]=identity
        db.rollback()
        if set(known)!={1,2}:raise ValueError("Unexpected physical pair")
        for did in (1,2):
            addrs={int(k) for ident in known[did].values() for k in ident}
            for stamp in stamps:
                budget()
                cache={}
                verified={}
                def pick(a):
                    budget()
                    if a in verified:return verified[a]
                    c.execute("START TRANSACTION READ ONLY")
                    try:
                        c.execute("SELECT frame_id,raw_uint16 FROM rakurs_modbus_register_samples FORCE INDEX (ix_raw_register_device_time) WHERE device_id=%s AND function_code=3 AND register_address=%s AND observed_at_utc>=%s AND observed_at_utc<%s AND quality='good' AND ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') ORDER BY observed_at_utc,poll_id,frame_id LIMIT 1",
                                  (did,a,stamp,stamp+timedelta(minutes=20)))
                        row=c.fetchone()
                        if not row:
                            stats[did]["missing_anchor_"+str(a)]+=1
                            return None
                        fid=row["frame_id"]
                        if fid not in cache:
                            c.execute(FRAME_SQL+"WHERE f.id=%s",(fid,))
                            f=c.fetchone()
                            if not f or f["device_id"]!=did or f["slave_id"]!=did:
                                raise ValueError("Frame physical identity mismatch")
                            f=verified_frame(c,f)
                            ident=identity_for(c,f,addrs)
                            match=any(all(ident.get(k)==v for k,v in x.items()) for x in known[did].values())
                            cache[fid]=(f,match)
                        f,match=cache[fid]
                        if word(f,a)!=row["raw_uint16"]:raise ValueError("Raw mismatch")
                        if not match:
                            stats[did]["identity_unverified_"+str(a)]+=1
                            return None
                        verified[a]=f
                        return f
                    finally:db.rollback()
                f=pick(637)
                if f:
                    w=group(f,[627,628,629,630,631,632,633,634,635,636,637,691,692,693,694,695])
                    if w:
                        p=signed(pair(w,636,694),32);u=pair(w,637,695);s=signed(u,32)
                        vi=round(sum(w[627+i]*abs(signed(w[630+i],16))/1000 for i in range(3)),3)
                        phase=[signed(pair(w,633+i,691+i),32) for i in range(3)]
                        stats[did]["power_same_frame"]+=1
                        stats[did]["S_equals_P"]+=int(s==p)
                        stats[did]["S_equals_abs_P"]+=int(s==abs(p))
                        stats[did]["P_negative"]+=int(p<0)
                        stats[did]["S_signed_negative"]+=int(s<0)
                        stats[did]["S_below_abs_P"]+=int(s<abs(p))
                        stats[did]["phase_VI_below_abs_P_gt_5pct"]+=int(vi<.95*abs(p))
                        observe(did,"P_W",p);observe(did,"S_signed_candidate_VA",s)
                        observe(did,"S_minus_abs_P",s-abs(p));observe(did,"sum_phase_UI_VA",vi)
                        emit("POWER_FRAME",device=did,window_utc=stamp,frame=f["frame_id"],at_utc=f["captured_at_utc"],
                             P=p,S_signed=s,S_unsigned=u,phase_P=phase,sum_UI=vi,
                             PF_candidate=round(p/s,6) if s>0 else None,raw=w)
                    else:stats[did]["power_incomplete_same_frame"]+=1
                # Never combine independently captured battery words.
                w=group(f,[586,587,588,589,590,591,592,593,594,595,596,597]) if f else None
                if not w:
                    f=pick(591)
                    w=group(f,[586,587,588,589,590,591,592,593,594,595,596,597]) if f else None
                if w:
                    v=w[587]/100;i1=signed(w[591],16)/100;i2=signed(w[594],16)/100
                    p=signed(w[590],16);calc=round(v*(i1+i2),3);calc1=round(v*i1,3)
                    stats[did]["battery_same_frame"]+=1
                    stats[did]["battery2_voltage_zero_current_nonzero"]+=int(w[593]==0 and i2!=0)
                    stats[did]["sum_current_closer_than_I1"]+=int(abs(p-calc)<abs(p-calc1))
                    observe(did,"I1_A",i1);observe(did,"I2_A_candidate",i2)
                    observe(did,"battery_power_minus_sum_VI_W",round(p-calc,3))
                    emit("BATTERY_FRAME",device=did,window_utc=stamp,frame=f["frame_id"],at_utc=f["captured_at_utc"],
                         voltage=v,I1=i1,I2_candidate=i2,P=p,VI1=calc1,VI_sum=calc,raw=w)
                else:stats[did]["battery_incomplete_same_frame"]+=1
                for a,aa,kind in [(710,range(710,716),"REACTIVE"),(716,range(716,719),"RUNTIME_PV"),(482,range(482,494),"RIDE_THROUGH")]:
                    f=pick(a)
                    if f:
                        # Individual documented words may be present without entire group.
                        raw={k:word(f,k) for k in aa}
                        for k,n in raw.items():observe(did,"raw_"+str(k),n)
                        emit(kind+"_FRAME",device=did,window_utc=stamp,frame=f["frame_id"],at_utc=f["captured_at_utc"],raw=raw)
                stats[did]["windows_processed"]+=1
                if stats[did]["windows_processed"]%8==0:
                    emit("V1057_PROGRESS",device=did,processed=stats[did]["windows_processed"],total=len(stamps),elapsed=round(time.monotonic()-start,2))
            emit("V1057_DEVICE",device=did,stats=dict(stats[did]),ranges=ranges[did])
        emit("V1057_SUMMARY",windows=len(stamps),counts={k:dict(v) for k,v in stats.items()},elapsed=round(time.monotonic()-start,2))
        print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nV1057_HISTORY_QUALIFICATION=COMPLETE")
finally:
    db.close()
PY
