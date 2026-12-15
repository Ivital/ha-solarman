#!/usr/bin/env bash
# Read-only destination-key inventory of already qualified incident fields.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 2 && -f "$1" && -f "$2" ]]
PID=$(systemctl show rakurs-standalone.service -p MainPID --value)
[[ "$PID" =~ ^[1-9][0-9]*$ ]]
ENV_ARGS=()
while IFS= read -r -d '' ENTRY; do
    case "$ENTRY" in
        RAKURS_DB_USER=*|RAKURS_DB_PASSWORD_FILE=*|RAKURS_MYSQL_*=*) ENV_ARGS+=("$ENTRY");;
    esac
done < "/proc/$PID/environ"
runuser -u rakurs -- env "${ENV_ARGS[@]}" PYTHONPATH=/opt/rakurs \
 /var/lib/rakurs/.venv/bin/python -B -u - 3<"$1" 4<"$2" <<'PY'
import os,json
from collections import Counter
from datetime import datetime
from standalone.app import open_db
from standalone.verified_decode import approved_mapping_revisions
from standalone.counter_estimates import SITE_COUNTERS

def emit(event,**data):
    print(event,json.dumps(data,default=str,ensure_ascii=False),flush=True)

def read_log(fd,marker,prefix,summary_prefix):
    rows=[];complete=False;summary=None
    with os.fdopen(fd,encoding="utf-8") as src:
        for line in src:
            complete |= line.strip()==marker
            if line.startswith(prefix+" "):rows.append(json.loads(line.split(" ",1)[1]))
            if line.startswith(summary_prefix+" "):summary=json.loads(line.split(" ",1)[1])
    if not complete or summary is None:
        raise ValueError("Incomplete qualification log")
    return rows,summary

a,sa=read_log(3,"STRICT_REPLAY_PLAN=COMPLETE","STRICT_PLAN_FRAME","STRICT_PLAN_SUMMARY")
b,sb=read_log(4,"HISTORICAL_VARIANT_QUALIFICATION=COMPLETE","HISTORICAL_VARIANT_FIELD","HISTORICAL_VARIANT_SUMMARY")
assert sa["strict_good"]==43716 and sb["candidate_states"]["good"]==13439
items=[]
for r in a:
    for field in r["field_ids"]:
        items.append(("A",r["frame_id"],r["poll_id"],r["device"],field,datetime.fromisoformat(r["at"]),None))
for r in b:
    items.append(("B",r["frame_id"],r["poll_id"],2,r["field_id"],datetime.fromisoformat(r["at"]),r["mapping_revision"]))
assert Counter(r[0] for r in items)=={"A":43716,"B":13439}
assert len({(r[1],r[4]) for r in items})==len(items)
assert all(0<r[2]<=1340720 and r[3] in (1,2) and datetime(2026,12,15,10,5)<=r[5]<datetime(2026,12,15,11,35) for r in items)
db=open_db()
try:
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")
        checkpoint=cur.fetchone()["last_poll_id"]
        assert checkpoint>=1340720
        cur.execute("SELECT b.*,s.signal_key FROM rakurs_decoder_bindings b LEFT JOIN rakurs_signals s ON s.id=b.signal_id WHERE b.enabled=1 AND b.device_id IN (1,2)")
        bindings={(r["device_id"],r["field_id"]):r for r in cur.fetchall()}
        db.rollback()
        assert Counter(k[0] for k in bindings)=={1:220,2:206}
        fkeys=Counter((r[3],r[4],r[5]) for r in items)
        skeys=Counter((r[3],bindings[r[3],r[4]]["signal_id"],r[5]) for r in items if bindings[r[3],r[4]]["signal_id"] is not None)
        revisions={k:set(approved_mapping_revisions(v)) for k,v in bindings.items()}
        def read_keys(table,column,keys,cols):
            keys=tuple(dict.fromkeys(keys))
            if not keys:return {}
            sql="SELECT "+cols+" FROM "+table+" WHERE (device_id,"+column+",observed_at_utc) IN ("+",".join(["(%s,%s,%s)"]*len(keys))+")"
            cur.execute(sql,tuple(x for k in keys for x in k))
            rows=cur.fetchall()
            result={(r["device_id"],r[column],r["observed_at_utc"]):r for r in rows}
            if len(result)!=len(rows) or not set(result)<=set(keys):
                raise ValueError("Unexpected or duplicate destination rows")
            return result
        totals=Counter()
        counters=Counter()
        for offset in range(0,len(items),128):
            part=items[offset:offset+128]
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            fields=[(r[3],r[4],r[5]) for r in part]
            signals=[(r[3],bindings[r[3],r[4]]["signal_id"],r[5]) for r in part if bindings[r[3],r[4]]["signal_id"] is not None]
            e=read_keys("rakurs_decoded_evidence","field_id",fields,"device_id,field_id,observed_at_utc,frame_id,poll_id,mapping_revision,signal_id")
            f=read_keys("rakurs_modbus_field_samples","field_id",fields,"device_id,field_id,observed_at_utc,quality,ingest_source")
            s=read_keys("rakurs_samples","signal_id",signals,"device_id,signal_id,observed_at_utc,quality,ingest_source")
            for pack,fid,pid,did,field,at,rev in part:
                bind=bindings[did,field]
                sig=bind["signal_id"]
                fk=(did,field,at)
                sk=(did,sig,at)
                er,fr,sr=e.get(fk),f.get(fk),s.get(sk)
                def good(row):
                    return row is not None and row["quality"]=="good" and row["ingest_source"]=="rakurs_verified_decoder"
                if fkeys[fk]>1 or (sig is not None and skeys[sk]>1):
                    state="duplicate_candidate_key"
                elif er is not None and good(fr) and (sig is None or good(sr)) and er["frame_id"]==fid and er["poll_id"]==pid and er["signal_id"]==sig and er["mapping_revision"] in revisions[did,field] and (rev is None or er["mapping_revision"]==rev):
                    state="matching_occupied_metadata"
                elif er is not None or fr is not None or sr is not None:
                    state="occupied_conflict"
                elif pack=="B" and rev not in revisions[did,field]:
                    state="vacant_unapproved_revision"
                else:
                    state="vacant"
                totals[pack,state]+=1
                if bind["signal_key"] in SITE_COUNTERS:counters[pack,state]+=1
                if state in ("duplicate_candidate_key","occupied_conflict"):
                    emit("DESTINATION_CONFLICT",package=pack,frame_id=fid,field_id=field,device=did,at=at,state=state)
            db.rollback()
            if offset%4096==0 or offset+128>=len(items):
                emit("DESTINATION_PROGRESS",processed=min(offset+128,len(items)),total=len(items))
        for (pack,state),n in sorted(totals.items()):
            emit("DESTINATION_RESULT",package=pack,state=state,fields=n,counters=counters[pack,state])
        assert sum(totals.values())==57155
        emit("DESTINATION_SUMMARY",fields=sum(totals.values()),checkpoint=checkpoint,conflicts=sum(n for (p,s),n in totals.items() if s in ("duplicate_candidate_key","occupied_conflict")),mode="read_only",value_equivalence_verified=False)
finally:
    try:db.rollback()
    finally:db.close()
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
print("DESTINATION_AUDIT=COMPLETE")
PY
