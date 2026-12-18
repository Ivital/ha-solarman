#!/usr/bin/env bash
# RAKURS: bounded read-only synchronous reactive-power archive audit.
# No deployment, no direct Modbus I/O, no MySQL writes. Evidence is not approval.
set -Eeuo pipefail
umask 077
exec 2>&1
if [[ ${1:-} == --self-test && $# == 1 ]]; then
    PYTHON=(python3 -B -u - --self-test)
else
    [[ $EUID == 0 && $# == 0 ]]
    PYTHON=(runuser -u rakurs -- env
        PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web
        RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password
        RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret
        RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem
        /var/lib/rakurs/.venv/bin/python -B -P -u -)
fi
"${PYTHON[@]}" <<'PY'
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json, sys, time

PENDING = tuple(range(710,716))
GRID_REF = {621,625,690}
INV_REF = set(range(627,636)) | {691,692,693}
REFERENCE = tuple(sorted(GRID_REF | INV_REF))
TARGET = set(PENDING) | set(REFERENCE)
MASK = set()
START = datetime(2026, 12, 3, 22)
MAX_SECONDS = 1800
MAX_PAIRS_PER_WINDOW = 24
MAX_DT = 5.0
from bisect import bisect_left
from math import sqrt, tan, acos, hypot

def emit(label, **data):
    print(label, json.dumps(data, ensure_ascii=False, default=str, sort_keys=True), flush=True)

def signed16(w):
    return w - 65536 if w >= 32768 else w

def intersect(start, count):
    return TARGET.intersection(range(start, start + count))

def digest_addresses():
    return sha256(",".join(map(str, PENDING)).encode()).hexdigest()

class Stats:
    def __init__(self):
        self.words = Counter()
        self.last_value = None
        self.first_utc = None
        self.last_utc = None
        self.approved = 0
        self.unapproved = 0
        self.changed = 0
        self.previous = None
    def add(self, value, stamp, approved, address):
        if approved:
            self.approved += 1
            if address not in MASK:
                self.words[value] += 1
                if self.previous is not None and self.previous != value:
                    self.changed += 1
                self.previous = value
                if self.last_utc is None or stamp >= self.last_utc:
                    self.last_value = value
            self.first_utc = min(self.first_utc, stamp) if self.first_utc else stamp
            self.last_utc = max(self.last_utc, stamp) if self.last_utc else stamp
        else:
            self.unapproved += 1
    def report(self):
        vals = list(self.words)
        return dict(approved_frames=self.approved, unapproved_identity_frames=self.unapproved,
                    distinct_approved_values=len(vals) if vals else None,
                    raw_min=min(vals) if vals else None, raw_max=max(vals) if vals else None,
                    s16_min=min(map(signed16, vals)) if vals else None,
                    s16_max=max(map(signed16, vals)) if vals else None,
                    zero_frames=self.words.get(0, 0) if vals else None,
                    ffff_frames=self.words.get(65535, 0) if vals else None,
                    first_approved_utc=self.first_utc, last_approved_utc=self.last_utc,
                    last_approved_raw=self.last_value,
                    semantic_approved=False)

def classify(latest, stats):
    if stats.approved:
        return "wire_and_approved_identity_observed"
    if stats.unapproved:
        return "wire_observed_identity_not_approved"
    if latest == "not_found":
        return "no_successful_sample_in_scanned_windows"
    return "insufficient_or_unverified_evidence"

def signed32(lo, hi):
    raw=lo | hi<<16
    return raw-(1<<32) if raw>=1<<31 else raw

def nearest_pairs(qrows, refs):
    refs=sorted(refs,key=lambda r:(r["captured_at_utc"],r["frame_id"]))
    times=[r["captured_at_utc"] for r in refs]
    candidates=[]
    for q in sorted(qrows,key=lambda r:(r["captured_at_utc"],r["frame_id"])):
        t=q["captured_at_utc"]
        j=bisect_left(times,t)
        options=refs[max(0,j-1):j+1]
        if not options: continue
        p=min(options,key=lambda r:abs((r["captured_at_utc"]-t).total_seconds()))
        dt=abs((p["captured_at_utc"]-t).total_seconds())
        if dt<MAX_DT: candidates.append((q,p))
    n=len(candidates)
    if n>MAX_PAIRS_PER_WINDOW:
        return n,[candidates[i*(n-1)//(MAX_PAIRS_PER_WINDOW-1)] for i in range(MAX_PAIRS_PER_WINDOW)]
    return n,candidates

def sync_result(q,p):
    out={}
    if GRID_REF.issubset(p):
        grid_p=signed32(p[625],p[690])
        pf=signed16(p[621])/1000
        qr=sum(signed16(q[a]) for a in range(710,713))
        pred=abs(grid_p)*tan(acos(abs(pf))) if 0<abs(pf)<=1 else None
        out["grid"]=dict(P_W=grid_p,PF=pf,Q_raw_sum=qr,Q_var_scale1=qr,Q_var_scale10=qr*10,
                         expected_abs_Q_var=pred)
    if INV_REF.issubset(p):
        out["phases"]=[]
        for i in range(3):
            u=p[627+i]/10
            amp=abs(signed16(p[630+i]))/100
            pw=signed32(p[633+i],p[691+i])
            qr=signed16(q[713+i])
            va=u*amp
            out["phases"].append(dict(phase="ABC"[i],U_V=u,I_A=amp,P_W=pw,Q_raw=qr,
                S_UI_VA=va,expected_abs_Q_var=sqrt(max(0,va*va-pw*pw)) if va>=abs(pw) else None,
                S_PQ_scale1_VA=hypot(pw,qr),S_PQ_scale10_VA=hypot(pw,10*qr),
                S_UI_ge_abs_P=va>=abs(pw)))
    return out

def selftest():
    assert signed32(65535,65535)==-1
    q={710:65500,711:65500,712:65500,713:12,714:0,715:0}
    p={621:64856,625:1016,690:0}
    g=sync_result(q,p)["grid"]
    assert g["Q_raw_sum"]==-108 and abs(g["expected_abs_Q_var"]-1095.505)<.01
    p.update({a:0 for a in INV_REF}); p.update({627:2300,630:100,633:200})
    assert abs(sync_result(q,p)["phases"][0]["expected_abs_Q_var"]-113.578)<.01
    t=datetime(2026,12,10)
    def row(i,dt):return dict(frame_id=i,captured_at_utc=t+timedelta(seconds=dt))
    assert nearest_pairs([row(1,0)],[row(2,5)])[0]==0
    assert nearest_pairs([row(1,0)],[row(2,4)])[0]==1
    assert nearest_pairs([row(i,i) for i in range(50)],[row(i+100,i) for i in range(50)])[0]==50
    print("SYNC_REACTIVE_SELFTEST=PASS",flush=True)

def audit():
    from standalone import app as web
    from standalone.decoder_worker import FRAME_SQL, verified_frame, identity_for
    from standalone.verified_decode import parse_json, approved_identity_variants, DecodeError, binding_offsets

    begun = time.monotonic()
    def budget():
        if time.monotonic() - begun >= MAX_SECONDS:
            raise TimeoutError("Audit wall-clock budget exceeded")
    db = web.open_db()
    stats = defaultdict(Stats)
    latest = {}
    latest_detail = {}
    seen = {}
    active = defaultdict(set)
    counters = Counter()
    done = False
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None)
    width=timedelta(minutes=20)
    windows=[(t,t+width) for t in (
        datetime(2026,12,3,22),datetime(2026,12,5,23,21),datetime(2026,12,8,0,43),
        datetime(2026,12,10,2,5),datetime(2026,12,12,3,26),datetime(2026,12,14,4,48),
        datetime(2026,12,16,6,10),datetime(2026,12,18,7,32))]
    end=cutoff.replace(second=0,microsecond=0)
    if end>=windows[-1][1]+width: windows.append((end-width,end))
    windows=[(lo,hi) for lo,hi in windows if hi<=cutoff]
    if not windows: raise ValueError("No closed audit window")
    emit("SYNC_SCOPE",devices=[1,2],sample_windows=windows,mode="read_only",
         max_dt_exclusive_seconds=MAX_DT,max_pairs_per_device_window=MAX_PAIRS_PER_WINDOW,
         reference_addresses=REFERENCE,reactive_addresses=PENDING,semantic_approval=False)
    poll_sql = (
        "SELECT id FROM rakurs_modbus_poll_runs FORCE INDEX (ix_modbus_poll_device_time) "
        "WHERE device_id=%s AND observed_at_utc>=%s AND observed_at_utc<%s "
        "ORDER BY observed_at_utc,id LIMIT 257"
    )
    def frame_meta_sql(n):
        return (
            "SELECT f.id AS frame_id,f.start_address,f.requested_count,f.captured_at_utc "
            "FROM rakurs_modbus_poll_runs p FORCE INDEX (PRIMARY) "
            "STRAIGHT_JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id "
            "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
            "WHERE p.id IN ("+",".join(["%s"]*n)+") AND p.device_id=%s AND p.slave_id=%s "
            "AND p.quality='good' AND p.status='complete' AND p.request_count=p.response_count "
            "AND p.response_count>0 AND p.exception_count=0 "
            "AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
            "AND f.function_code=3 AND f.status='ok' LIMIT 2049"
        )
    def timeout_error(exc):
        return bool(exc.args and exc.args[0] in (3024,1205,1213))
    try:
        with db.cursor() as c:
            c.execute("SET SESSION MAX_EXECUTION_TIME=1500")
            c.execute("START TRANSACTION READ ONLY")
            try:
                c.execute("SELECT b.*,d.model,f.field_key FROM rakurs_decoder_bindings b "
                          "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                          "JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                          "JOIN rakurs_parallel_members m ON m.device_id=d.id "
                          "WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' "
                          "AND m.member_verified=1 AND m.transport_verified=1")
                known = defaultdict(dict)
                for b in c.fetchall():
                    if b["model"] != "SUN-20K-SG05LP3-EU-SM2":
                        raise ValueError("Unexpected device model")
                    did=b["device_id"]
                    for ident in (parse_json(b["identity_words_json"]), *(x for x,_ in approved_identity_variants(b))):
                        if not ident: raise ValueError("Empty identity")
                        known[did][json.dumps(ident,sort_keys=True)] = ident
                    if b["function_code"]==3:
                        for off in binding_offsets(b):
                            a=b["start_address"]+off
                            if a in TARGET: active[did,a].add(b["field_key"])
                if set(known) != {1,2}: raise ValueError("Unexpected physical pair")
                addrs={did:{int(k) for ident in known[did].values() for k in ident} for did in (1,2)}
                c.execute("EXPLAIN "+poll_sql,(1,windows[0][0],windows[0][1]))
                plan=c.fetchall()
                if not plan or any(q.get("type")=="ALL" or not q.get("key") for q in plan):
                    raise RuntimeError("Unindexed poll lookup; abort to protect live DB")
                emit("BULK_POLL_PLAN",keys=[q.get("key") for q in plan])
            finally:
                db.rollback()
            def capture(did, fid):
                budget()
                cachekey=(did,fid)
                if cachekey in seen: return seen[cachekey]
                counters["distinct_frames_attempted"] += 1
                c.execute(FRAME_SQL+"WHERE f.id=%s",(fid,))
                f=c.fetchone()
                if not f or f["device_id"]!=did or f["slave_id"]!=did or f["function_code"]!=3:
                    raise ValueError("Physical source frame mismatch")
                if not START<=f["captured_at_utc"]<cutoff:
                    raise ValueError("Capture outside audit scope")
                try:
                    f=verified_frame(c,f)
                    ident=identity_for(c,f,addrs[did])
                except DecodeError:
                    counters["wire_or_identity_integrity_errors"]+=1
                    emit("BULK_FRAME_REJECTED",device=did,frame=fid,reason="archived wire/identity validation")
                    seen[cachekey]=None
                    return None
                approved=any(all(ident.get(k)==v for k,v in x.items()) for x in known[did].values())
                values={a:f["words"][a-f["start_address"]]
                        for a in intersect(f["start_address"],len(f["words"]))}
                seen[cachekey]=(f["captured_at_utc"],values,approved,json.dumps(ident,sort_keys=True))
                for a,val in values.items():
                    if a in PENDING:
                        stats[did,a].add(val,f["captured_at_utc"],approved,a)
                        key=(did,a)
                        detail=latest_detail.get(key)
                        if detail is None or (f["captured_at_utc"],fid)>(detail["utc"],detail["frame"]):
                            latest[key]="approved_identity" if approved else "unapproved_identity"
                            latest_detail[key]=dict(frame=fid,utc=f["captured_at_utc"],raw=None if a in MASK else val)
                counters["approved_identity_frames" if approved else "unapproved_identity_frames"]+=1
                emit("BULK_FRAME",device=did,frame=fid,poll=f["poll_id"],utc=f["captured_at_utc"],
                     start=f["start_address"],count=len(f["words"]),approved_identity=approved,
                     words={str(a):(None if a in MASK else v) for a,v in sorted(values.items())},
                     redacted_addresses=sorted(MASK.intersection(values)))
                return seen[cachekey]

            def read(sql, params):
                budget()
                c.execute("START TRANSACTION READ ONLY")
                try:
                    c.execute(sql,params)
                    return c.fetchall()
                finally:
                    db.rollback()

            class DiscoveryGap(RuntimeError): pass

            def poll_ids(did,lo,hi):
                try:
                    rows=read(poll_sql,(did,lo,hi))
                    if len(rows)<257:
                        return [r["id"] for r in rows]
                except Exception as exc:
                    if not timeout_error(exc): raise
                    counters["retried_sql_timeouts"]+=1
                if hi-lo<=timedelta(seconds=1):
                    raise DiscoveryGap("Poll slice limit/timeout at minimum interval")
                mid=lo+(hi-lo)/2
                return poll_ids(did,lo,mid)+poll_ids(did,mid,hi)

            def frame_rows(did,ids):
                if not ids: return []
                try:
                    rows=read(frame_meta_sql(len(ids)),(*ids,did,did))
                    if len(rows)<2049: return rows
                except Exception as exc:
                    if not timeout_error(exc): raise
                    counters["retried_sql_timeouts"]+=1
                if len(ids)==1:
                    raise DiscoveryGap("Frame batch limit/timeout for single poll")
                mid=len(ids)//2
                return frame_rows(did,ids[:mid])+frame_rows(did,ids[mid:])

            for i,(lo,hi) in enumerate(windows):
                for did in (1,2):
                    budget()
                    qrows=[]; refs=[]
                    # Index ranges never exceed two minutes; the frame query sees at most 16 poll IDs.
                    t=lo
                    window_errors=0
                    while t<hi:
                        stop=min(hi,t+timedelta(minutes=2))
                        try:
                            ids=poll_ids(did,t,stop)
                            counters["poll_ids_scanned"]+=len(ids)
                            for offset in range(0,len(ids),16):
                                for row in frame_rows(did,ids[offset:offset+16]):
                                    if not lo<=row["captured_at_utc"]<hi: continue
                                    covered=intersect(row["start_address"],row["requested_count"])
                                    if set(PENDING).issubset(covered): qrows.append(row)
                                    if (GRID_REF | INV_REF).issubset(covered): refs.append(row)
                        except DiscoveryGap as exc:
                            window_errors+=1
                            counters["discovery_gaps"]+=1
                            emit("BULK_WINDOW_GAP",device=did,lo=t,hi=stop,reason=str(exc))
                        t=stop
                    matched,pairs=nearest_pairs(qrows,refs)
                    counters["candidate_pairs"]+=matched
                    counters["selected_pairs"]+=len(pairs)
                    for qrow,prow in pairs:
                        budget()
                        c.execute("START TRANSACTION READ ONLY")
                        try:
                            q=capture(did,qrow["frame_id"]); p=capture(did,prow["frame_id"])
                            if q is None or p is None:
                                window_errors+=1; continue
                            dt=(q[0]-p[0]).total_seconds()
                            if not q[2] or not p[2] or q[3]!=p[3] or abs(dt)>=MAX_DT:
                                counters["rejected_pairs"]+=1
                                emit("SYNC_PAIR_REJECT",device=did,q_frame=qrow["frame_id"],
                                     ref_frame=prow["frame_id"],dt=dt,reason="identity or time mismatch")
                                continue
                            if not set(PENDING).issubset(q[1]) or not (GRID_REF | INV_REF).issubset(p[1]):
                                window_errors+=1; continue
                            result=sync_result(q[1],p[1])
                            counters["approved_pairs"]+=1
                            counters["nonzero_inverter_Q_pairs"]+=int(any(q[1][a]!=0 for a in (713,714,715)))
                            emit("SYNC_PAIR",device=did,q_frame=qrow["frame_id"],ref_frame=prow["frame_id"],
                                q_utc=q[0],ref_utc=p[0],dt_seconds=dt,**result)
                        except Exception as exc:
                            if not timeout_error(exc): raise
                            window_errors+=1
                            counters["capture_sql_timeouts"]+=1
                            emit("SYNC_PAIR_REJECT",device=did,reason="SQL timeout",code=exc.args[0])
                        finally:
                            db.rollback()
                    counters["completed_device_windows"]+=1
                    if window_errors: counters["device_windows_with_gaps"]+=1
                    emit("SYNC_PROGRESS",device=did,window=i+1,total=len(windows),lo=lo,hi=hi,
                         reactive_frames=len(qrows),reference_frames=len(refs),candidate_pairs=matched,
                         selected_pairs=len(pairs),gaps=window_errors,elapsed=round(time.monotonic()-begun,1))

            done=not counters["device_windows_with_gaps"]
    finally:
        db.close()
        emit("SYNC_SUMMARY",complete=done,expected_device_windows=2*len(windows),
             elapsed=round(time.monotonic()-begun,1),semantic_approval=False,**counters)
        print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nSYNC_REACTIVE_AUDIT="+("COMPLETE" if done else "INCOMPLETE"),flush=True)
    if not done:
        raise SystemExit(2)

if __name__=="__main__":
    if sys.argv[1:]==["--self-test"]:
        selftest()
    elif not sys.argv[1:]:
        audit()
    else:
        raise SystemExit("Unexpected arguments")
PY
