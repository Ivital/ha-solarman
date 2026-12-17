#!/usr/bin/env bash
# Register chain audit: full catalog, latest observations, bounded exact archive inventory.
# No acquisition changes, no wire requests, no writes. Default: point-read matrix only.
set -Eeuo pipefail
# The operator tees stdout; include diagnostics and tracebacks in the same log.
exec 2>&1
[[ $EUID == 0 && $# -le 2 ]]
# Dedicated continuation: only Deye 2, no repeat of accepted Deye 1 matrix.
echo "=== Installed acquisition / decoder modules ==="
for root in /opt/rakurs /opt/rakurs-poller /opt/rakurs-decoder; do
    for f in full_register_scan.py register_decoder.py paired_capture.py poll_worker.py verified_decode.py decoder_worker.py; do
        if [[ -f "$root/standalone/$f" ]]; then sha256sum "$root/standalone/$f"; fi
    done
done
systemctl show rakurs-poller.service rakurs-decoder.service -p Id -p ActiveState -p MainPID -p WorkingDirectory
# Extract only static plan metadata from the live poller installation.
# Isolate imports under its own user, without service credentials or approval flags.
PLAN=$(runuser -u rakurs-poller -- env -i PATH=/usr/bin:/bin PYTHONPATH=/opt/rakurs-poller \
 /opt/rakurs-poller/.venv/bin/python -B -P - <<'PLAN_PY'
import json
from pathlib import Path
from standalone import full_register_scan as scan, register_decoder as decoder, paired_capture as pair, poll_worker as poll
for module in (scan,decoder,pair,poll):
    assert Path(module.__file__).resolve().is_relative_to(Path("/opt/rakurs-poller"))
names=("PRIORITY","POWER_PRIORITY","ATOMIC_SPANS","CONFIG_SPANS","FAST","SLOW","FRESHNESS_SPANS")
print(json.dumps(dict(
    basis="installed poller static plan; enabled runtime modes not inferred",
    core=decoder.plan_candidate_reads()["requests"],
    supplemental=scan.supplemental_plan(),
    catalog_addresses=sorted(scan.catalog_addresses()),
    supplementary_spans={n:list(getattr(scan,n,())) for n in names},
    paired_wide=list(getattr(pair,"WIDE_SPANS",())),
    paired_legacy=list(getattr(pair,"SPANS",())),
    identity=list(getattr(pair,"IDENTITY_SPANS",())),
    counter_span=getattr(poll,"COUNTER_SNAPSHOT_SPAN",None),
    power_spans=sorted(getattr(poll,"POWER_SNAPSHOT_SPANS",())),
    wide_spans=sorted(getattr(poll,"WIDE_PAIRED_SPANS",()))
),sort_keys=True))
PLAN_PY
)
printf 'LIVE_POLLER_PLAN=%s\n' "$PLAN"
runuser -u rakurs -- env \
 RAKURS_AUDIT_PLAN="$PLAN" \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 /var/lib/rakurs/.venv/bin/python -B -P -u - "$@" <<'PY'
import json, os, sys, time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pymysql.err import OperationalError
from standalone import app as web
from standalone.verified_decode import approved_mapping_revisions, binding_span, binding_offsets, parse_json
from standalone.archive_integrity import register_numbers, reference_register_class
from standalone.decoder_worker import SOURCE_SQL
from standalone.counter_estimates import SITE_COUNTERS

ZONE=ZoneInfo("Europe/Kyiv")
def emit(label, **kw):
    print(label,json.dumps(kw,default=str,ensure_ascii=False),flush=True)
def utc(value):
    d=datetime.fromisoformat(value)
    if d.tzinfo is None:raise ValueError("Explicit timezone required")
    return d.astimezone(timezone.utc).replace(tzinfo=None)
def local(t):
    return t.replace(tzinfo=timezone.utc).astimezone(ZONE).isoformat()
def marks(items):
    return ",".join(["%s"]*len(items))
def read(c,sql,args=()):
    if not sql.startswith("SELECT "):raise ValueError("SELECT only")
    c.execute(sql,args)
    return c.fetchall()
def begin(c):
    c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
def rows_for_hour(db,slot,a,b,upper):
    with db.cursor() as c:
        begin(c)
        try:
            rows=read(c,"SELECT id,quality,status FROM rakurs_modbus_poll_runs FORCE INDEX (ix_modbus_poll_device_time) "
                      "WHERE device_id=%s AND observed_at_utc>=%s AND observed_at_utc<%s AND id<=%s "
                      "ORDER BY observed_at_utc,id LIMIT 10001",(slot,a,b,upper))
            if len(rows)>10000:raise ValueError("Poll hour bound exceeded")
            return rows
        finally:db.rollback()

def inspect(db,polls,bindings_by_device,shapes,revisions):
    stats=Counter();fields=Counter();issues=[]
    with db.cursor() as c:
        begin(c)
        try:
            ids=tuple(r["id"] for r in polls)
            stats["polls"]=len(ids)
            stats["good_polls"]=sum(r["quality"]=="good" for r in polls)
            frames=read(c,"SELECT f.id AS frame_id,p.id AS poll_id,p.device_id,p.slave_id,"
                        "p.quality AS poll_quality,p.status AS poll_status,p.transport,p.ingest_source,"
                        "p.request_count,p.response_count,p.exception_count,"
                        "f.captured_at_utc,f.function_code,f.start_address,f.requested_count,"
                        "f.status AS frame_status,fp.poll_id AS fingerprint "
                        "FROM rakurs_modbus_poll_runs p STRAIGHT_JOIN rakurs_modbus_frames f "
                        "ON p.id=f.poll_id AND p.device_id=f.device_id "
                        "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                        "WHERE p.id IN ("+marks(ids)+") ORDER BY p.id,f.sequence_no LIMIT 2049",ids)
            if len(frames)>2048:raise ValueError("Frame page bound exceeded")
            # Check every successful word frame, even without a decoder binding.
            # Distinguish archived wire frame metadata from persisted word coverage.
            successful=[f for f in frames if f["frame_status"]=="ok" and f["function_code"] in (3,4)]
            if successful:
                frame_ids=tuple(f["frame_id"] for f in successful)
                raw=read(c,"SELECT frame_id,COUNT(*) AS n,COUNT(DISTINCT register_address) AS distinct_n,"
                         "MIN(register_address) AS lo,MAX(register_address) AS hi,"
                         "SUM(quality='good') AS good FROM rakurs_modbus_register_samples "
                         "WHERE frame_id IN ("+marks(frame_ids)+") GROUP BY frame_id",frame_ids)
                actual={r["frame_id"]:r for r in raw}
                for f in successful:
                    start=f["start_address"];count=f["requested_count"]
                    row=actual.get(f["frame_id"])
                    n=row["n"] if row else 0
                    stats["expected_raw_words"]+=count
                    stats["stored_raw_words"]+=n
                    complete=bool(row and row["n"]==row["distinct_n"]==count
                                  and row["lo"]==start and row["hi"]==start+count-1)
                    stats["raw_word_complete_frames"]+=complete
                    if complete:
                        shape_key="|".join(str(f[k]) for k in ("device_id","function_code","start_address","requested_count"))
                        stats["complete_words|"+shape_key]+=1
                    if not complete:
                        stats["raw_word_mismatch_frames"]+=1
                        emit("RAW_WORD_MISMATCH",device=f["device_id"],frame_id=f["frame_id"],
                             poll_id=f["poll_id"],at=f["captured_at_utc"],fc=f["function_code"],
                             start=start,requested=count,stored=row)
            eligible=[]
            for f in frames:
                stats["frames"]+=1
                shape_key="|".join(str(f[k]) for k in ("device_id","function_code","start_address","requested_count"))
                stats["span|"+shape_key+"|"+f["frame_status"]]+=1
                if f["frame_status"]!="ok":
                    stats["failed_frames"]+=1
                    continue
                if (f["poll_quality"]!="good" or f["poll_status"]!="complete"
                    or f["request_count"]!=f["response_count"] or not f["response_count"] or f["exception_count"]!=0
                    or f["fingerprint"] is None
                    or f["slave_id"]!=f["device_id"] or f["device_id"] not in (1,2)
                    or f["function_code"] not in (3,4)
                    or f["transport"] not in ("gateway","modbus-tcp")
                    or f["ingest_source"] not in ("rakurs_full_scan","rakurs_poll_worker")):
                    stats["excluded_metadata_frames"]+=1
                    continue
                shape=tuple(f[k] for k in ("device_id","function_code","start_address","requested_count"))
                if shape not in shapes:
                    shapes[shape]=[b for b in bindings_by_device[f["device_id"]]
                        if b["function_code"]==f["function_code"]
                        and f["start_address"]<=b["start_address"]
                        and b["start_address"]+b["_span"]<=f["start_address"]+f["requested_count"]]
                bs=shapes[shape]
                stats["eligible_frames"]+=1
                if not bs:
                    stats["no_binding_frames"]+=1
                    continue
                eligible.append((f,bs))
            if not eligible:return stats,fields,issues
            frame_ids=tuple(f["frame_id"] for f,bs in eligible)
            evidence=read(c,"SELECT e.frame_id,e.field_id,e.mapping_revision,e.signal_id,e.poll_id,"
                          "e.device_id,e.observed_at_utc,s.field_id AS present_field,"
                          "s.quality AS field_quality,s.ingest_source AS field_source,"
                          "m.signal_id AS present_signal,m.quality AS signal_quality,m.ingest_source AS signal_source "
                          "FROM rakurs_decoded_evidence e FORCE INDEX (fk_decoder_evidence_frame) "
                          "LEFT JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id "
                          "AND s.field_id=e.field_id AND s.observed_at_utc=e.observed_at_utc "
                          "LEFT JOIN rakurs_samples m ON m.device_id=e.device_id AND m.signal_id=e.signal_id "
                          "AND m.observed_at_utc=e.observed_at_utc "
                          "WHERE e.frame_id IN ("+marks(frame_ids)+") LIMIT "+str(len(frame_ids)*1000+1),frame_ids)
            if len(evidence)>len(frame_ids)*1000:raise ValueError("Evidence page bound exceeded")
            by_key=defaultdict(list)
            for e in evidence:by_key[e["frame_id"],e["field_id"]].append(e)
            for f,bs in eligible:
                problems=defaultdict(list)
                for b in bs:
                    did,field,sid=b["device_id"],b["field_id"],b["signal_id"]
                    stats["expected_fields"]+=1
                    stats["expected_signals"]+=sid is not None
                    found=by_key.get((f["frame_id"],field),[])
                    if not found:state="missing_evidence"
                    elif len(found)!=1:state="ambiguous_evidence"
                    else:
                        e=found[0]
                        if (e["device_id"],e["poll_id"],e["observed_at_utc"],e["signal_id"])!=(did,f["poll_id"],f["captured_at_utc"],sid) or e["mapping_revision"] not in revisions[did,field]:
                            state="evidence_mismatch"
                        elif e["present_field"] is None:state="missing_field_sample"
                        elif e["field_quality"]!="good" or e["field_source"]!="rakurs_verified_decoder":state="rejected_field_sample"
                        elif sid is not None and e["present_signal"] is None:state="missing_signal_sample"
                        elif sid is not None and (e["signal_quality"]!="good" or e["signal_source"]!="rakurs_verified_decoder"):state="rejected_signal_sample"
                        else:state="matching_metadata"
                    stats[state]+=1
                    fields[did,field,b["field_key"],b["signal_key"],state]+=1
                    if state!="matching_metadata":
                        problems[state].append(field)
                        if b["signal_key"] in SITE_COUNTERS:stats["unresolved_counter_fields"]+=1
                    else:stats["matching_signals"]+=sid is not None
                if problems:
                    stats["unresolved_frames"]+=1
                    issues.append(dict(frame_id=f["frame_id"],poll_id=f["poll_id"],device_id=f["device_id"],
                        at=f["captured_at_utc"],missing_fields=sum(map(len,problems.values())),
                        by_state=dict(problems)))
            return stats,fields,issues
        finally:db.rollback()

def bounded_page(db,polls,*args):
    try:return inspect(db,polls,*args)
    except OperationalError as exc:
        if exc.args[0] not in (1205,1213,3024) or len(polls)<=8:raise
        # No partial results are published before a full successful page.
        mid=len(polls)//2
        a,b,c=bounded_page(db,polls[:mid],*args)
        x,y,z=bounded_page(db,polls[mid:],*args)
        a.update(x);b.update(y);c.extend(z)
        return a,b,c

db=web.open_db()
try:
    with db.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME=3000")
        begin(cur)
        now=read(cur,"SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        upper=read(cur,"SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")[0]["last_poll_id"]
        bindings=read(cur,"SELECT b.*,f.field_key,s.signal_key "
                      "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                      "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                      "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                      "JOIN rakurs_parallel_members m ON m.device_id=d.id "
                      "WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' "
                      "AND m.member_verified=1 AND m.transport_verified=1")
        db.rollback()
    by_device=defaultdict(list)
    revisions={}
    for b in bindings:
        b["_span"]=binding_span(b)
        by_device[b["device_id"]].append(b)
        revisions[b["device_id"],b["field_id"]]=frozenset(approved_mapping_revisions(b))
    if set(by_device)!={1,2}:raise ValueError("Expected both commissioned inverters")
    # Inventory all catalog entries, including disabled and unbound fields.
    with db.cursor() as c:
        begin(c)
        try:
            catalog=read(c,"SELECT id,field_key,field_name,group_name,platform,unit,registers_json,derived,verified FROM rakurs_modbus_fields ORDER BY id LIMIT 10001")
            inventory=read(c,"SELECT * FROM rakurs_modbus_register_inventory LIMIT 10001")
            signals=read(c,"SELECT id,signal_key,unit FROM rakurs_signals ORDER BY id LIMIT 10001")
            all_bindings=read(c,"SELECT b.device_id,b.field_id,b.signal_id,b.enabled,b.function_code,b.start_address,b.word_count,b.rule_json,b.mapping_revision,b.identity_variants_json,b.approved_at_utc FROM rakurs_decoder_bindings b WHERE b.device_id IN (1,2) ORDER BY b.device_id,b.field_id")
            settings=read(c,"SELECT enabled,interval_seconds FROM rakurs_poll_settings WHERE id=1")
        finally:db.rollback()
    if any(len(rows)>10000 for rows in (catalog,inventory,signals)):raise ValueError("Catalog limit")
    emit("CATALOG_COUNTS",fields=len(catalog),inventory_rows=len(inventory),signals=len(signals),
         all_bindings=len(all_bindings),active_bindings=len(bindings),poll_settings=settings)
    # Catalog was already emitted by the earlier run, but keep a compact
    # reproducible snapshot here with the same stable IDs.
    emit("CATALOG_PROFILES",counts=dict(Counter(x["profile_name"] for x in inventory)))
    for item in catalog:emit("CATALOG_FIELD",**item)
    plan=json.loads(os.environ["RAKURS_AUDIT_PLAN"])
    emit("PLAN",**plan)
    planned={(3,a) for a in plan["catalog_addresses"]}
    planned.update((g["function_code"],a) for g in plan["core"]
                   for a in range(g["start_address"],g["start_address"]+g["register_count"]))
    spans=[span for k in ("supplemental","paired_wide","paired_legacy","identity","power_spans","wide_spans") for span in plan[k]]
    spans.extend(span for group in plan["supplementary_spans"].values() for span in group)
    if plan["counter_span"]:spans.append(plan["counter_span"])
    planned.update((3,a) for start,count in spans for a in range(start,start+count))
    field_words={f["id"]:register_numbers(f["registers_json"]) for f in catalog}
    reference={(3,a) for words in field_words.values() for a in words or ()}
    for item in inventory:
        a=item.get("register_address",item.get("address"))
        fc=item.get("function_code",3)
        if type(a) is int and type(fc) is int and fc in (3,4):reference.add((fc,a))
    active={(b["device_id"],b["field_id"]):b for b in bindings}
    configured={(b["device_id"],b["field_id"]):b for b in all_bindings}
    addr_fields=defaultdict(list)
    for f in catalog:
        for a in field_words[f["id"]] or ():addr_fields[a].append(f["field_key"])
    emit("PLAN_CATALOG_CROSSCHECK",planned=len(planned),reference=len(reference),
         reference_without_plan=sorted(reference-planned),planned_without_reference=sorted(planned-reference))
    chain_errors=[]
    # No LATERAL, no recursive fan-out, no historical full-table GROUP BY.
    chain_start=time.monotonic()
    def budget():
        if time.monotonic()-chain_start>360:
            raise RuntimeError("Register chain time budget exceeded (360 s); incomplete audit")
    raw_sql=("SELECT frame_id,observed_at_utc,function_code,register_address,raw_uint16 "
             "FROM rakurs_modbus_register_samples FORCE INDEX (ix_raw_register_device_time) WHERE device_id=%s AND function_code=%s "
             "AND register_address=%s AND quality='good' "
             "AND ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
             "ORDER BY observed_at_utc DESC,poll_id DESC,frame_id DESC LIMIT 1")
    def latest_raw(c,did,batch):
        found=[]
        begin(c)
        try:
            for fc,address in batch:
                budget()
                try:
                    found.extend(read(c,raw_sql,(did,fc,address)))
                except OperationalError as exc:
                    if exc.args[0] not in (1205,1213,3024):raise
                    entry=dict(stage="raw_latest",device=did,fc=fc,address=address,error=repr(exc))
                    chain_errors.append(entry);emit("CHAIN_ERROR",**entry)
                    db.rollback()
                    if len(chain_errors)>=3:raise RuntimeError("Point lookup failures: stop before more database load")
                    begin(c)
            return found
        finally:db.rollback()
    with db.cursor() as c:
        c.execute("SHOW INDEX FROM rakurs_modbus_register_samples")
        indexes=defaultdict(list)
        for item in c.fetchall():indexes[item["Key_name"]].append((item["Seq_in_index"],item["Column_name"]))
        emit("RAW_INDEXES",indexes={k:[col for _,col in sorted(v)] for k,v in indexes.items()})
        c.execute("SET SESSION MAX_EXECUTION_TIME=1500")
        for address in (22,588,610,10000,20000):
            c.execute("EXPLAIN "+raw_sql,(2,3,address))
            emit("RAW_POINT_EXPLAIN",address=address,plan=c.fetchall())
        db.rollback()
    for did in (2,):
        emit("CHAIN_STAGE",device=did,stage="raw_latest_begin")
        bound=defaultdict(list)
        for b in by_device[did]:
            for off in binding_offsets(b):
                bound[b["function_code"],b["start_address"]+off].append(b["field_key"])
        addresses=sorted(planned|reference|set(bound))
        raw_latest={}
        # Small, indexed latest-address lookups independent of archive age.
        with db.cursor() as c:
            for i in range(0,len(addresses),32):
                batch=addresses[i:i+32]
                found=latest_raw(c,did,batch)
                for row in found:raw_latest[row["function_code"],row["register_address"]]=row
                if i%64==0:emit("CHAIN_PROGRESS",device=did,stage="raw_latest",processed=i+len(batch),total=len(addresses),observed=len(raw_latest),elapsed=round(time.monotonic()-chain_start,2))
        failed_keys={(e["fc"],e["address"]) for e in chain_errors if e["device"]==did and e["stage"]=="raw_latest"}
        counts=Counter()
        for fc,a in addresses:
            row=raw_latest.get((fc,a))
            state=("raw_and_bound" if bound[fc,a] else "raw_without_binding") if row else ("bound_not_observed" if bound[fc,a] else "not_observed")
            if (fc,a) in failed_keys:state="lookup_error"
            counts[state]+=1
            emit("REGISTER_CHAIN",device=did,fc=fc,address=a,hex_address=f"0x{a:04X}",
                 planned=(fc,a) in planned,reference_fields=addr_fields[a],active_fields=bound[fc,a],
                 state=state,latest=row,age_seconds=(datetime.now(timezone.utc).replace(tzinfo=None)-row["observed_at_utc"]).total_seconds() if row else None)
        # Reuse the production provenance validator for all latest fields.
        emit("CHAIN_STAGE",device=did,stage="field_latest_begin")
        with web.app.app_context():
            ro=web.conn()
            with ro.cursor() as c:
                c.execute("SET SESSION MAX_EXECUTION_TIME=3000")
                begin(c)
            try:
                latest=[]
                for i,f in enumerate(catalog):
                    budget()
                    try:latest.extend(web.latest_modbus_fields(did,field_key=f["field_key"]))
                    except OperationalError as exc:
                        emit("CHAIN_ERROR",stage="field_latest",device=did,field_key=f["field_key"],error=repr(exc))
                        raise
                    if (i+1)%64==0:
                        ro.rollback()
                        emit("CHAIN_PROGRESS",device=did,stage="field_latest",processed=i+1,total=len(catalog),elapsed=round(time.monotonic()-chain_start,2))
                        with ro.cursor() as c:begin(c)
            finally:ro.rollback()
        if len(latest)!=len(catalog):raise ValueError("Latest field catalog incomplete")
        latest={f["field_key"]:f for f in latest}
        fcounts=Counter()
        for f in catalog:
            fid=f["id"];b=active.get((did,fid));cfg=configured.get((did,fid))
            words=field_words[fid]
            item=latest[f["field_key"]]
            selected=[b["start_address"]+off for off in binding_offsets(b)] if b else None
            fc=b["function_code"] if b else 3
            needed=selected if selected is not None else words
            raw_seen=sum((fc,a) in raw_latest for a in needed or ())
            # Individually observed words do not establish a coherent multiword frame.
            state=("active_verified_latest" if item["physical_verified"]==1 else "active_no_verified_latest") if b else (
                   "configured_inactive" if cfg else "unbound_all_reference_words_seen" if needed and raw_seen==len(needed)
                   else "unbound_some_reference_words_seen" if raw_seen else "unbound_no_reference_words_seen" if needed else "no_reference_words")
            fcounts[state]+=1
            emit("FIELD_CHAIN",device=did,field_id=fid,field_key=f["field_key"],name=f["field_name"],unit=f["unit"],
                 group=f["group_name"],platform=f["platform"],derived=f["derived"],catalog_words=words,
                 binding_words=selected,fc=fc,fc_basis="binding" if b else "reference_assumed_fc03",
                 raw_words_seen=raw_seen,required_words=len(needed or ()),state=state,
                 binding_enabled=bool(cfg and cfg["enabled"]),signal_id=cfg["signal_id"] if cfg else None,
                 signal_key=b["signal_key"] if b else None,
                 rule=parse_json(cfg["rule_json"]) if cfg else None,
                 mapping_revision=cfg["mapping_revision"] if cfg else None,
                 age_class=reference_register_class(needed or []),latest=item)
        # Exact indexed lookup of latest value for every signal, including unbound.
        emit("CHAIN_STAGE",device=did,stage="signal_latest_begin")
        sig_counts=Counter()
        sig_bindings={b["signal_id"]:b["field_key"] for b in by_device[did] if b["signal_id"] is not None}
        with db.cursor() as c:
            for i in range(0,len(signals),128):
                batch=signals[i:i+128]
                begin(c)
                try:
                    vals=[]
                    for sig in batch:
                        budget()
                        vals.extend(read(c,"SELECT signal_id,observed_at_utc,value_decimal,quality,ingest_source "
                            "FROM rakurs_samples FORCE INDEX (PRIMARY) WHERE device_id=%s AND signal_id=%s "
                            "ORDER BY observed_at_utc DESC LIMIT 1",(did,sig["id"])))
                finally:db.rollback()
                emit("CHAIN_PROGRESS",device=did,stage="signal_latest",processed=i+len(batch),total=len(signals),elapsed=round(time.monotonic()-chain_start,2))
                vals={v["signal_id"]:v for v in vals}
                for sig in batch:
                    sid=sig["id"];val=vals.get(sid);binding=sig_bindings.get(sid)
                    state=("bound_with_sample" if val else "bound_without_sample") if binding else ("unbound_with_sample" if val else "unbound_without_sample")
                    sig_counts[state]+=1
                    emit("SIGNAL_CHAIN",device=did,signal_id=sid,signal_key=sig["signal_key"],unit=sig["unit"],
                         active_field=binding,state=state,latest=val)
        emit("DEVICE_CHAIN_SUMMARY",device=did,addresses=dict(counts),fields=dict(fcounts),signals=dict(sig_counts),
             plan_reference_union=len(addresses),active_binding_words=sum(bool(keys) for keys in bound.values()))

    emit("REGISTER_CHAIN_RESULT",device=2,complete=not chain_errors,errors=chain_errors,elapsed=round(time.monotonic()-chain_start,2),mode="read_only")
    # Default is a standalone catalog/point-read pass. Do not start the
    # expensive historical audit until the matrix has been inspected.
    if True:
        print("MYSQL_WRITES=0")
        print("MODBUS_COMMANDS_SENT=0")
        print("REGISTER_CHAIN="+("INCOMPLETE" if chain_errors else "COMPLETE"))
        raise SystemExit(bool(chain_errors))
    last=utc(sys.argv[2]) if len(sys.argv)>2 else (now-timedelta(minutes=5)).replace(minute=0,second=0,microsecond=0)
    first=utc(sys.argv[1]) if len(sys.argv)>1 else last-timedelta(hours=2)
    if not first<last<=now or last-first>timedelta(hours=6):raise ValueError("Unexpected archive range")
    if any(t.minute or t.second or t.microsecond for t in (first,last)):raise ValueError("Whole-hour bounds required")
    emit("FULL_INVENTORY_SCOPE",start=local(first),end=local(last),checkpoint=upper,
         binding_counts={k:len(v) for k,v in by_device.items()},mode="read_only",
         basis="good physical frame metadata and approved current variants; not value re-decode")
    a=first;total=Counter();all_fields=Counter();day_totals=defaultdict(Counter)
    errors=list(chain_errors);completed_hours=0;shapes={};span_counts=Counter();word_spans=Counter()
    with db.cursor() as c:
        begin(c)
        try:
            for did in (1,2):
                n=read(c,"SELECT COUNT(*) AS n FROM rakurs_modbus_poll_runs FORCE INDEX (ix_modbus_poll_device_time) WHERE device_id=%s AND observed_at_utc >= %s AND observed_at_utc < %s AND id>%s",(did,first,last,upper))[0]["n"]
                emit("POLLS_AFTER_CHECKPOINT",device=did,count=n)
        finally:db.rollback()
    while a<last:
        b=min(a+timedelta(hours=1),last)
        for slot in (1,2):
            t0=time.monotonic();hour=Counter();hf=Counter();ok=True
            try:
                polls=rows_for_hour(db,slot,a,b,upper)
                for start in range(0,len(polls),128):
                    page=polls[start:start+128]
                    try:
                        stats,fs,issues=bounded_page(db,page,by_device,shapes,revisions)
                    except Exception as exc:
                        db.rollback();ok=False
                        errors.append({"hour":local(a),"device":slot,"first_poll":page[0]["id"],"last_poll":page[-1]["id"],"error":repr(exc)})
                        emit("FULL_INVENTORY_ERROR",**errors[-1])
                        continue
                    hour.update(stats);hf.update(fs)
                    for issue in issues:emit("FULL_INVENTORY_FRAME",**issue)
                    time.sleep(.03)
                if ok:completed_hours+=1
                if hour["polls"]!=len(polls):ok=False
            except Exception as exc:
                db.rollback();ok=False
                errors.append({"hour":local(a),"device":slot,"error":repr(exc)})
                emit("FULL_INVENTORY_ERROR",**errors[-1])
            for k in list(hour):
                if k.startswith("span|"):
                    span_counts[k[5:]]+=hour.pop(k)
                elif k.startswith("complete_words|"):
                    word_spans[k[15:]]+=hour.pop(k)
            total.update(hour);all_fields.update(hf)
            day_totals[local(a)[:10],slot].update(hour)
            emit("FULL_INVENTORY_HOUR",hour=local(a),device=slot,complete=ok,
                 seconds=round(time.monotonic()-t0,3),stats=dict(hour))
        a=b
    address_counts=defaultdict(Counter)
    for key,n in sorted(span_counts.items()):
        did,fc,start,count,status=key.split("|",4)
        did,fc,start,count=map(int,(did,fc,start,count))
        emit("CAPTURE_SPAN",device=did,fc=fc,start=start,count=count,status=status,frames=n)
        if fc in (3,4):
            for address in range(start,start+count):
                address_counts[did,fc,address]["requested_frames"]+=n
                address_counts[did,fc,address]["successful_frames" if status=="ok" else "failed_frames"]+=n
    for key,n in word_spans.items():
        did,fc,start,count=map(int,key.split("|"))
        for address in range(start,start+count):
            address_counts[did,fc,address]["complete_word_frames"]+=n
    for (did,fc,address),counts in sorted(address_counts.items()):
        emit("CAPTURE_ADDRESS_WINDOW",device=did,fc=fc,address=address,counts=dict(counts))
    for (d,slot),counts in sorted(day_totals.items()):
        emit("FULL_INVENTORY_DAY",date=d,device=slot,stats=dict(counts))
    for (slot,fid,key,signal,state),count in sorted(all_fields.items(),key=lambda x:(x[0][0],x[0][1],x[0][4])):
        emit("FULL_INVENTORY_FIELD",device=slot,field_id=fid,field_key=key,signal_key=signal,state=state,count=count)
    expected_hours=int((last-first).total_seconds()//3600)*2
    complete=not errors and completed_hours==expected_hours
    emit("FULL_INVENTORY_SUMMARY",complete=complete,completed_device_hours=completed_hours,
         expected_device_hours=expected_hours,checkpoint=upper,stats=dict(total),errors=len(errors),
         unresolved_fields=total["expected_fields"]-total["matching_metadata"],
         scope="raw word presence and active field/evidence/signal metadata; no independent ADU or numerical re-decode")
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("REGISTER_END_TO_END="+("COMPLETE" if complete else "INCOMPLETE"))
    raise SystemExit(not complete)
finally:db.close()
PY
