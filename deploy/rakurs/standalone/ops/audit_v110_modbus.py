#!/usr/bin/env python3
"""Read-only inventory and latest physical-evidence audit; no direct Modbus traffic."""
from collections import Counter,defaultdict
import json
from time import monotonic
import pymysql
from flask import g
from standalone.app import app,open_db,rows,one,parallel_registered_devices,latest_modbus_fields,modbus_coverage
from standalone.full_register_scan import catalog_addresses
from standalone.verified_decode import binding_offsets

def emit(label,data):
    print(label,json.dumps(data,default=str,ensure_ascii=False,separators=(",",":")),flush=True)

RAW_BATCH=64
RAW_POINT_SQL=(
    "(SELECT x.register_address AS address,x.function_code,x.frame_id,"
    "x.raw_uint16,x.observed_at_utc "
    "FROM rakurs_modbus_register_samples x FORCE INDEX (ix_raw_register_device_time) "
    "WHERE x.device_id=%s AND x.function_code=%s AND x.register_address=%s "
    "AND x.observed_at_utc<=%s AND x.quality='good' "
    "AND x.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
    "ORDER BY x.observed_at_utc DESC LIMIT 1)"
)

def latest_raw_inventory(did,inventory,now,slot):
    """Bound each lookup to one index prefix; avoid a correlated global sort.

    A same-timestamp tie is immaterial to presence/age coverage. The raw word
    is illustrative only, never used here to decode or approve a mapping.
    """
    found={}
    def fetch(batch):
        if not batch:return
        params=tuple(v for r in batch for v in (did,r["function_code"],r["address"],now))
        try:
            result=rows(" UNION ALL ".join([RAW_POINT_SQL]*len(batch)),params)
        except pymysql.MySQLError as exc:
            if not exc.args or exc.args[0]!=3024:raise
            if len(batch)==1:
                emit("RAW_LOOKUP_TIMEOUT",{"slot":slot,"address":batch[0]["address"],"function_code":batch[0]["function_code"]})
                raise
            mid=len(batch)//2
            fetch(batch[:mid])
            fetch(batch[mid:])
            return
        for r in result:
            key=(r["function_code"],r["address"])
            if key in found:raise RuntimeError("Duplicate raw lookup result")
            found[key]=r
    t=monotonic()
    for i in range(0,len(inventory),RAW_BATCH):
        fetch(inventory[i:i+RAW_BATCH])
        if (i+RAW_BATCH)%320==0 or i+RAW_BATCH>=len(inventory):
            emit("RAW_LOOKUP_PROGRESS",{"slot":slot,"checked":min(i+RAW_BATCH,len(inventory)),"total":len(inventory),"observed":len(found),"seconds":round(monotonic()-t,3)})
    return [found.get((r["function_code"],r["address"]),{**r,"frame_id":None,
            "raw_uint16":None,"observed_at_utc":None}) for r in inventory]

def audit_slot(d,inventory,now,field_count):
    did=d["id"]
    slot=d["slot_no"]
    raw=latest_raw_inventory(did,inventory,now,slot)
    assert len(raw)==len(inventory)
    counts=Counter()
    raw_map={}
    missing=[]
    stale=[]
    for r in raw:
        key=(r["function_code"],r["address"])
        stamp=r["observed_at_utc"]
        if stamp is None:
            counts["missing"]+=1
            missing.append(key)
            continue
        age=(now-stamp).total_seconds()
        state="last_120s" if age<=120 else "last_hour" if age<=3600 else "older"
        counts[state]+=1
        raw_map[key]=r
        if state=="older":stale.append(key)
    emit("RAW_COVERAGE",{"slot":slot,"inventory":len(inventory),"observed":len(raw_map),**counts})
    emit("RAW_MISSING",{"slot":slot,"fc_address":missing})
    emit("RAW_OLDER_THAN_HOUR",{"slot":slot,"fc_address":stale})
    data=latest_modbus_fields(did)
    assert len(data)==field_count==len({r["field_key"] for r in data}),"Incomplete or duplicate field inventory"
    coverage=modbus_coverage(data)
    emit("FIELD_COVERAGE",{"slot":slot,**coverage})
    bindings=rows("SELECT b.*,f.field_key,s.signal_key,s.unit AS signal_unit,f.unit AS field_unit "
                  "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                  "LEFT JOIN rakurs_signals s ON s.id=b.signal_id WHERE b.device_id=%s",(did,))
    mapped={r["field_key"]:r for r in bindings}
    groups=defaultdict(Counter)
    gap=defaultdict(list)
    battery=[]
    for f in data:
        k=f["field_key"]
        b=mapped.get(k)
        state=f["coverage_state"]
        groups[f["group_name"]][state]+=1
        if not f["binding_active"]:
            reason="derived_unbound" if f["derived"] else "binding_disabled_or_identity_mismatch" if b else "no_binding"
        elif not f["physical_verified"]:
            reason="active_without_valid_current_evidence"
        else:
            reason=state
        if reason not in ("fresh","archived"):
            gap[reason].append(k)
        if any(w in (f["group_name"]+" "+f["field_name"]).lower() for w in ("battery","bms","cell","soh")):
            item={x:f[x] for x in ("field_key","field_name","group_name","unit","derived","quality","observed_at_utc","age_seconds","binding_active","physical_verified","coverage_state","value_decimal","value_text","registers_json")}
            if b:
                addresses=[b["start_address"]+n for n in binding_offsets(b)]
                item["binding_signal"]=b["signal_key"]
                item["binding_addresses"]=addresses
                item["latest_raw"]=[{k:r[k] for k in ("address","raw_uint16","observed_at_utc","frame_id")} if r else {"address":a,"state":"missing"} for a in addresses for r in [raw_map.get((b["function_code"],a))]]
                # Latest words may come from different frames; do not decode them together.
                item["latest_words_one_frame"]=all(r.get("frame_id") is not None for r in item["latest_raw"]) and len({r.get("frame_id") for r in item["latest_raw"]})==1
            battery.append(item)
    emit("FIELD_GROUPS",{"slot":slot,"groups":groups})
    emit("FIELD_GAPS",{"slot":slot,"reasons":gap})
    emit("BINDINGS",{"slot":slot,"total":len(bindings),"enabled":sum(bool(b["enabled"]) for b in bindings),"signal_mapped":sum(b["signal_id"] is not None for b in bindings)})
    # Direct archive query includes signals omitted by the small parallel snapshot.
    signals=rows("SELECT s.signal_key,s.unit,m.value_decimal,m.quality,m.observed_at_utc,m.ingest_source,"
                 "b.enabled,b.field_id,b.serial_number AS binding_serial,e.mapping_revision AS evidence_revision,b.mapping_revision AS binding_revision,"
                 "fs.quality AS field_quality,fs.value_decimal AS field_value,fs.ingest_source AS field_source "
                 "FROM rakurs_signals s LEFT JOIN rakurs_decoder_bindings b ON b.device_id=%s AND b.signal_id=s.id "
                 "LEFT JOIN rakurs_samples m ON m.device_id=%s AND m.signal_id=s.id "
                 "AND m.observed_at_utc=(SELECT x.observed_at_utc FROM rakurs_samples x "
                 "WHERE x.device_id=%s AND x.signal_id=s.id ORDER BY x.observed_at_utc DESC LIMIT 1) "
                 "LEFT JOIN rakurs_decoded_evidence e ON e.device_id=m.device_id AND e.signal_id=s.id AND e.field_id=b.field_id "
                 "AND e.observed_at_utc=m.observed_at_utc "
                 "LEFT JOIN rakurs_modbus_field_samples fs ON fs.device_id=e.device_id AND fs.field_id=e.field_id "
                 "AND fs.observed_at_utc=e.observed_at_utc ORDER BY s.signal_key",(did,did,did))
    signal_counts=Counter()
    relevant=[]
    for s in signals:
        stamp=s["observed_at_utc"]
        age=(now-stamp).total_seconds() if stamp else None
        verified=bool(d["kind"]=="inverter" and d["member_verified"] and d["transport_verified"] and s["enabled"] and s["binding_serial"]==d["serial_number"] and s["quality"]=="good" and s["ingest_source"]=="rakurs_verified_decoder" and s["value_decimal"] is not None and s["evidence_revision"] and s["evidence_revision"]==s["binding_revision"] and s["field_quality"]=="good" and s["field_source"]=="rakurs_verified_decoder" and s["field_value"] is not None)
        state=("invalid_time" if age is None or age<0 else "fresh" if age<=120 else "archived") if verified else "unverified" if stamp is not None else "missing"
        signal_counts[state]+=1
        if s["signal_key"].startswith(("battery_","bms_")):
            relevant.append({k:s[k] for k in ("signal_key","unit","value_decimal","quality","observed_at_utc","ingest_source","enabled")} | {"evidence_state":state,"age_seconds":age})
    emit("SIGNAL_COVERAGE",{"slot":slot,"catalog":len(signals),**signal_counts})
    emit("BATTERY_SIGNALS",{"slot":slot,"signals":relevant})
    emit("BATTERY_FIELDS",{"slot":slot,"fields":battery})
    emit("BMS_RAW_EXTENDED",{"slot":slot,"planned":sum(r["address"]>=10000 for r in inventory),"observed":sum(a>=10000 for _,a in raw_map),"last_hour":sum(a>=10000 and (now-r["observed_at_utc"]).total_seconds()<=3600 for (_,a),r in raw_map.items())})

def main():
    started=monotonic()
    with app.app_context():
        db=open_db()
        try:
            g.mysql=db
            with db.cursor() as c:
                c.execute("SET SESSION MAX_EXECUTION_TIME=5000")
                c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            now=one("SELECT UTC_TIMESTAMP(6) AS now_utc")["now_utc"]
            devices=parallel_registered_devices()
            assert [d["slot_no"] for d in devices]==[1,2]
            assert len({d["id"] for d in devices})==2
            assert all(d["kind"]=="inverter" and d["member_verified"] and d["transport_verified"] for d in devices)
            inventory=rows("SELECT address,function_code FROM rakurs_modbus_register_inventory ORDER BY address")
            field_count=one("SELECT COUNT(*) AS n FROM rakurs_modbus_fields")["n"]
            planned=catalog_addresses()
            emit("INVENTORY",{"utc":now,"fields":field_count,"sql_addresses":len(inventory),"scan_addresses":len(planned),"scan_not_in_sql":sorted(planned-{r["address"] for r in inventory if r["function_code"]==3}),"sql_not_in_scan":sorted(r["address"] for r in inventory if r["function_code"]==3 and r["address"] not in planned)})
            for d in devices:
                audit_slot(d,inventory,now,field_count)
            try:
                progress=one("SELECT last_poll_id,updated_at_utc FROM rakurs_decoder_progress WHERE id=1")
                newest=one("SELECT MAX(id) AS newest FROM rakurs_modbus_poll_runs")["newest"]
                emit("DECODER_CHECKPOINT",{"progress":progress,"latest_poll_id":newest})
            except pymysql.MySQLError as exc:
                if not exc.args or exc.args[0] not in (1142,1146,1356):raise
                emit("DECODER_CHECKPOINT",{"state":"not_accessible","mysql_code":exc.args[0]})
        finally:
            db.rollback()
            g.pop("mysql",None)
            db.close()
    emit("ELAPSED_SECONDS",round(monotonic()-started,3))
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS=0")
    print("RAKURS_V110_INVENTORY_AUDIT=COMPLETE")

if __name__=="__main__":main()
