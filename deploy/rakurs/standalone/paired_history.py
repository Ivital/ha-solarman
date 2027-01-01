"""Bounded history keyed by real archived physical batch IDs.

Every accepted point retains per-field observation times and frame IDs.
The plot coordinate is the first request time, not a simultaneous reading.
No historical fallback, interpolation, or topology certification.
"""
from collections import defaultdict
import json
from datetime import datetime, timedelta
from time import monotonic

from . import paired_snapshot as ps

MAX_WINDOW=timedelta(minutes=10)
MAX_BATCHES=128
CHUNK=16
BUDGET=8
CORE_KEYS=("p3_0155","p3_0156","p3_0211","p3_0220")
CHANNELS={"battery_soc":"p3_0155","battery_power":"p3_0156",
          "load_power":"p3_0211","pv_power":"p3_0220"}


def gap(batch,at,reason):
    return {"batch_id":batch,"at":at,"state":reason,"devices":[],
            "totals":None,"aggregation_verified":False}


def project(devices,batch,frames,raw,evidence,lo,hi):
    """Reuse the live wire/evidence verifier, with a historical cutoff.

    Never change its freshness policy for the live endpoint. In history
    the last captured stamp is the reference time for this exact batch.
    """
    stamps=[f["captured_at_utc"] for f in frames]
    if not stamps or any(not isinstance(t,datetime) for t in stamps):
        return gap(batch,None,"invalid_time")
    first,last=min(stamps),max(stamps)
    if first<lo or last>hi:
        return gap(batch,first,"boundary_incomplete")
    r=ps.build_report(devices,batch,frames,raw,evidence,last)
    if r["state"]!="available":
        return gap(batch,first,r["state"])
    result=[]
    for d in r["devices"]:
        f=d["fields"]
        if any(k not in f for k in CORE_KEYS):
            return gap(batch,first,"missing_core_evidence")
        native=[x for k,x in f.items() if x["signal_key"]=="grid_power"
                and ps.FIELD_LAYOUT[k][0]==604 and x["unit"]=="W"]
        if len(native)!=1:
            return gap(batch,first,"missing_or_ambiguous_native_grid")
        channels={key:f[field] for key,field in CHANNELS.items()}
        channels["grid_power"]=native[0]
        if not 0<=channels["battery_soc"]["value"]<=100:
            return gap(batch,first,"invalid_soc")
        result.append({"device_id":d["device_id"],"channels":channels})
    balance=r["provisional_balance"]
    if balance["state"]!="available" or balance["grid_source"]!="native_grid_report":
        return gap(batch,first,"invalid_power_evidence")
    return {"batch_id":batch,"at":first,"last_at":last,"state":"available",
            "capture_layout":r["capture_layout"],"wire_verified":True,
            "core_span_seconds":r["core_span_seconds"],"frame_ids":r["frame_ids"],
            "devices":result,"totals":balance["totals"],
            "bms_current":r["devices"][0]["fields"].get("p3_0119"),
            "generator_power_master":r["devices"][0]["fields"].get("p3_0219"),
            # Inverter conversion losses from the same verified frames, per
            # device in slot order. Optional: a missing report is null, never 0.
            "inverter_losses":[d["fields"].get("p3_0195") for d in r["devices"]],
            "aggregation_verified":False,"estimated":True}


def marks(n):
    return ",".join(["%s"]*n)


RAW_COLUMNS=("poll_id","device_id","register_address","raw_uint16",
             "observed_at_utc","function_code","quality","ingest_source")


def unpack_raw_groups(groups,frame_ids,nwords):
    """Lossless transport only. The unchanged wire verifier checks every word."""
    seen=set()
    result=[]
    for group in groups:
        fid=group["frame_id"]
        count=group["word_count"]
        if fid not in frame_ids or fid in seen or type(count) is not int or count<1:
            raise ValueError("Invalid raw frame group")
        seen.add(fid)
        if len(result)+count>nwords:
            raise ValueError("Paired history raw overflow")
        words=json.loads(group["words_json"])
        if not isinstance(words,list) or len(words)!=count:
            raise ValueError("Invalid raw group coverage")
        for word in words:
            if not isinstance(word,list) or len(word)!=len(RAW_COLUMNS):
                raise ValueError("Invalid raw group shape")
            item=dict(zip(RAW_COLUMNS,word),frame_id=fid)
            if item["observed_at_utc"] is not None:
                item["observed_at_utc"]=datetime.fromisoformat(item["observed_at_utc"])
            result.append(item)
    return result


def load_points(query,devices,lo,hi):
    if not lo<hi<=lo+MAX_WINDOW:
        raise ValueError("Expected bounded paired history window")
    pair=ps.physical_pair(devices)
    if pair is None:
        return {"state":"unavailable","reason":"unverified_pair","points":[]}
    # Discover every matching physical poll, including incomplete batches.
    limit=MAX_BATCHES*8
    candidates=query("SELECT poll_uid,observed_at_utc FROM rakurs_modbus_poll_runs FORCE INDEX (ix_modbus_poll_device_time) "
                     "WHERE device_id IN (%s,%s) AND observed_at_utc BETWEEN %s AND %s "
                     "AND (LEFT(poll_uid,5)='v96p_' OR LEFT(poll_uid,6)='v100p_') "
                     "ORDER BY observed_at_utc,id LIMIT "+str(limit+1),(*pair,lo,hi))
    if len(candidates)>limit:
        raise ValueError("Paired history discovery overflow")
    batches={}
    for row in candidates:
        uid=row["poll_uid"]
        if not isinstance(uid,str) or not ps.UID.fullmatch(uid):
            raise ValueError("Invalid historical batch UID")
        batch=uid.rsplit("_",1)[0]
        batches.setdefault(batch,row["observed_at_utc"])
    if len(batches)>MAX_BATCHES:
        raise ValueError("Paired history batch overflow")
    output=[]
    keys=list(batches)
    for offset in range(0,len(keys),CHUNK):
        chunk=keys[offset:offset+CHUNK]
        uids=tuple(f"{batch}_{n:02d}" for batch in chunk
                   for n in range(1,len(ps.batch_layout(batch)[1])+1))
        nwords=sum(2*sum(n for _,n in ps.batch_layout(batch)[0]) for batch in chunk)
        frames=query("SELECT p.poll_uid,f.id AS frame_id,p.id AS poll_id,p.device_id,d.serial_number,"
                     "p.status AS poll_status,p.request_count,p.response_count,p.exception_count,"
                     "p.slave_id,p.transport,p.quality,p.ingest_source,f.captured_at_utc,f.function_code,"
                     "f.start_address,f.requested_count,f.status,f.request_bytes,f.response_bytes "
                     "FROM rakurs_modbus_frames f JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
                     "JOIN rakurs_devices d ON d.id=p.device_id "
                     "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                     "WHERE p.poll_uid IN ("+marks(len(uids))+") ORDER BY p.poll_uid LIMIT "+str(len(uids)+1),uids)
        if len(frames)>len(uids) or len({f["frame_id"] for f in frames})!=len(frames):
            raise ValueError("Paired history frame overflow")
        by_batch=defaultdict(list)
        frame_batch={}
        for f in frames:
            batch=f["poll_uid"].rsplit("_",1)[0]
            if f["poll_uid"] not in uids:
                raise ValueError("Unexpected historical frame")
            by_batch[batch].append(f)
            frame_batch[f["frame_id"]]=batch
        raw_by_batch=defaultdict(list)
        evidence_by_batch=defaultdict(list)
        ids=tuple(frame_batch)
        if ids:
            # A bounded inner read includes every raw row (even corrupt
            # metadata or duplicate addresses). No truncation by frame.
            # JSON preserves exact integers, text and microsecond timestamps;
            # the same Python verifier sorts and validates all raw words.
            groups=query("SELECT frame_id,COUNT(*) AS word_count,"
                         "JSON_ARRAYAGG(JSON_ARRAY(poll_id,device_id,register_address,raw_uint16,"
                         "CAST(observed_at_utc AS CHAR),function_code,quality,ingest_source)) AS words_json "
                         "FROM (SELECT frame_id,poll_id,device_id,register_address,raw_uint16,observed_at_utc,"
                         "function_code,quality,ingest_source FROM rakurs_modbus_register_samples "
                         "WHERE frame_id IN ("+marks(len(ids))+") LIMIT "+str(nwords+1)+") AS raw_words GROUP BY frame_id",ids)
            raw=unpack_raw_groups(groups,frame_batch,nwords)
            for r in raw:
                raw_by_batch[frame_batch[r["frame_id"]]].append(r)
            evidence=query("SELECT e.frame_id,e.poll_id,e.device_id,e.observed_at_utc,e.mapping_revision,"
                       "f.field_key,f.unit,s.value_decimal,s.quality,s.ingest_source,sg.signal_key "
                       "FROM rakurs_decoded_evidence e FORCE INDEX (fk_decoder_evidence_frame) "
                       "STRAIGHT_JOIN rakurs_decoder_bindings b ON b.device_id=e.device_id AND b.field_id=e.field_id "
                       "AND b.enabled=1 AND (b.mapping_revision=e.mapping_revision OR COALESCE(JSON_CONTAINS(b.identity_variants_json,JSON_OBJECT('base_revision',b.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1) AND b.signal_id <=> e.signal_id "
                       "STRAIGHT_JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                       "STRAIGHT_JOIN rakurs_modbus_fields f ON f.id=e.field_id "
                       "STRAIGHT_JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id AND s.field_id=e.field_id "
                       "AND s.observed_at_utc=e.observed_at_utc "
                       "LEFT JOIN rakurs_signals sg ON sg.id=b.signal_id "
                       "WHERE e.frame_id IN ("+marks(len(ids))+") AND f.field_key IN ("+
                       marks(len(ps.FIELD_LAYOUT))+") AND s.quality='good' "
                       "AND s.ingest_source='rakurs_verified_decoder' LIMIT "+str(len(chunk)*128+1),
                       ids+tuple(ps.FIELD_LAYOUT))
            if len(evidence)>len(chunk)*128:
                raise ValueError("Paired history evidence overflow")
            for r in evidence:
                evidence_by_batch[frame_batch[r["frame_id"]]].append(r)
        for batch in chunk:
            layout=ps.batch_layout(batch)
            fs=by_batch[batch]
            if any(ps.failed_pair_poll(f) for f in fs):
                point=gap(batch,batches[batch],"archived_poll_failed")
            elif len(fs)!=len(layout[1]):
                point=gap(batch,batches[batch],"incomplete_batch")
            elif len(raw_by_batch[batch])!=2*sum(n for _,n in layout[0]):
                point=gap(batch,batches[batch],"raw_coverage_mismatch")
            else:
                point=project(devices,batch,fs,raw_by_batch[batch],evidence_by_batch[batch],lo,hi)
            output.append(point)
    output.sort(key=lambda p:(p["at"] or lo,p["batch_id"]))
    available=sum(p["state"]=="available" for p in output)
    return {"state":"available" if available else "unavailable",
            "method":"physical_batch_v1","time_axis":"first_request_utc",
            "points":output,"complete_points":available,"excluded_batches":len(output)-available,
            "aggregation_verified":False,"physical_loss_verified":False,"estimated":True,
            "note":"Batch coordinate is not simultaneous measurement; original field times retained"}


def load_history(open_db,devices,lo,hi):
    if not lo<hi<=lo+MAX_WINDOW:
        raise ValueError("Expected bounded paired history window")
    started=monotonic()
    db=open_db()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            remaining=BUDGET-(monotonic()-started)
            if remaining<=0:
                raise TimeoutError("Paired history budget exceeded")
            if not sql.startswith("SELECT "):
                raise ValueError("Expected SELECT")
            with db.cursor() as cur:
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(min(1500,max(1,int(remaining*1000))))+") */ "+sql[7:],args)
                return list(cur.fetchall())
        now=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        hi=min(hi,now)
        if hi<=lo:
            return {"state":"unavailable","reason":"future_or_empty_window","points":[],
                    "aggregation_verified":False,"physical_loss_verified":False}
        result=load_points(query,devices,lo,hi)
        if monotonic()-started>BUDGET:
            raise TimeoutError("Paired history budget exceeded")
        return dict(result,start=lo,end=hi,source_cutoff_utc=now)
    finally:
        try:db.rollback()
        finally:db.close()
