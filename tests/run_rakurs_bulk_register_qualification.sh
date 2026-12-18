#!/usr/bin/env bash
# RAKURS: one bounded, read-only archive audit for all 473 pending FC03 addresses.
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

PENDING = tuple(map(int, "0,8,12,19,23,24,25,26,27,28,29,30,31,32,33,34,35,60,61,74,75,76,77,78,79,81,82,83,84,85,86,87,88,91,92,93,94,96,97,110,112,129,131,144,147,181,182,184,192,193,194,195,196,197,198,199,200,201,202,203,204,205,206,207,208,209,210,211,212,213,214,215,216,217,218,219,220,221,222,223,224,225,226,227,228,229,230,232,235,236,238,239,240,241,242,243,244,245,246,247,248,249,250,251,252,253,254,255,256,257,258,259,260,269,270,271,272,273,274,275,276,277,278,279,280,281,282,283,284,285,286,287,288,289,290,291,292,293,294,295,296,297,298,299,300,301,310,311,312,313,314,315,316,317,318,319,320,321,322,323,324,325,326,327,328,329,330,331,332,333,334,335,336,337,342,343,344,345,346,347,350,351,352,353,354,355,356,357,358,359,360,361,362,363,364,365,366,367,368,369,370,371,372,373,374,375,376,377,378,379,380,381,382,383,384,385,386,387,388,389,390,391,392,393,395,396,397,398,399,400,401,402,403,404,405,406,407,408,409,410,411,412,413,414,415,416,417,418,419,420,421,422,423,424,480,481,482,483,484,485,486,487,488,489,490,491,492,493,501,502,503,504,505,506,507,508,509,530,531,532,533,544,545,546,547,548,549,550,559,560,583,586,587,588,589,590,591,592,593,594,595,596,597,601,602,603,608,620,621,627,628,629,630,631,632,633,634,635,636,637,647,648,649,684,685,686,691,692,693,694,695,704,709,710,711,712,713,714,715,717,718,719,720,721,722,723,724,725,726,727,728,729,730,738,739,800,1000,1001,1002,1003,1004,1005,1006,1007,1012,1013,1014,1015,1016,1017,1018,1024,1030,1036,1037,1038,1039,1040,1041,1042,1043,1044,1045,1046,1047,1048,1049,1050,1100,1101,1104,1105,1106,1107,1108,1109,1110,1111,1112,1113,1114,1115,1117,1118,1119,1120,1121,10000,10001,10002,10003,10004,10005,10006,10007,10008,10009,10010,10011,10012,10013,10014,10015,10016,10017,10018,10019,10020,10021,10022,10032,10033,10034,10035,10036,10037,10038,10039,10040,10041,10042,10043,10044,10045,10046,10047,10048,10049,10050,10051,10052,10053,10054,10055,10056,10057,10058,10059,10060,10061,10062,10063,20000,20001,20002,20003,20004,20005,20006,20007,20008,20009,20010".split(",")))
REFERENCE = tuple(map(int, "1,2,3,4,5,6,7,10,11,13,14,15,16,17,18,20,21,22,36,62,63,64,80,98,99,100,101,102,103,104,105,106,107,108,109,111,113,114,115,116,117,118,119,120,121,122,123,124,125,126,127,128,130,132,133,134,135,136,137,138,139,140,141,142,143,145,146,148,149,150,151,152,153,154,155,156,157,158,159,160,161,162,163,164,165,166,167,168,169,170,171,172,173,174,175,176,177,178,179,180,183,185,186,187,188,189,190,191,231,233,234,237,340,341,500,512,513,514,515,516,517,518,519,520,521,522,523,524,525,526,527,528,529,534,535,536,537,538,539,540,541,551,552,553,554,555,556,557,558,598,599,600,604,605,606,607,609,610,611,612,613,614,615,616,617,618,619,622,623,624,625,638,640,641,642,643,644,645,646,650,651,652,653,655,656,657,658,659,661,662,663,664,665,666,667,668,669,670,671,672,673,674,675,676,677,678,679,680,681,682,683,687,688,689,690,696,697,698,699,700,701,702,703,705,706,707,708,716".split(",")))
TARGET = set(PENDING) | set(REFERENCE)
MASK = set(range(3, 8)) | set(range(10032, 10040))
START = datetime(2026, 12, 3, 22)
MAX_SECONDS = 1800
MAX_SHAPES_PER_WINDOW = 160
assert len(PENDING) == len(set(PENDING)) == 473
assert len(REFERENCE) == len(set(REFERENCE)) == 228
assert not set(PENDING) & set(REFERENCE)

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

def selftest():
    s = Stats()
    s.add(0, datetime(2026,12,4), True, 591)
    s.add(65535, datetime(2026,12,5), True, 591)
    s.add(1000, datetime(2026,12,6), False, 591)
    d = s.report()
    assert d["approved_frames"] == 2 and d["unapproved_identity_frames"] == 1
    assert d["raw_min"] == 0 and d["raw_max"] == 65535 and d["s16_min"] == -1
    assert d["zero_frames"] == 1 and d["ffff_frames"] == 1 and not d["semantic_approved"]
    assert classify("not_found", Stats()) == "no_successful_sample_in_scanned_windows"
    assert classify("not_attempted", Stats()) == "insufficient_or_unverified_evidence"
    m = Stats(); m.add(1234, datetime(2026,12,4), True, 10032)
    assert m.report()["last_approved_raw"] is None and m.report()["approved_frames"] == 1
    assert intersect(585, 16).issuperset({586,587,591,594})
    assert not intersect(65534, 2)
    print("BULK_REGISTER_SELFTEST=PASS", flush=True)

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
    # Recent coverage first; then seven evenly spaced 20-minute historical slices.
    # This is a finite sample, never an exhaustive search of the archive.
    recent_end = cutoff.replace(second=0,microsecond=0)
    width = timedelta(minutes=20)
    last_start = recent_end-width
    windows = []
    if last_start >= START:
        windows.append((last_start,recent_end))
        for j in range(7):
            lo = START+(last_start-START)*j/7
            lo = lo.replace(second=0,microsecond=0)
            if lo != last_start and (lo,lo+width) not in windows:
                windows.append((lo,lo+width))
    if not windows:
        raise ValueError("No closed audit window")
    emit("BULK_SCOPE", pending=len(PENDING),reference=len(REFERENCE),manifest_sha256=digest_addresses(),
         pending_addresses=PENDING,scope_start_utc=START,scope_end_utc=cutoff,devices=[1,2],
         historical_windows=len(windows),sample_windows=windows,
         strategy="bounded indexed poll windows; frames via explicit poll ids; newest eligible frame per shape per window",
         exhaustive_archive=False,semantic_approval=False,mode="read_only",version=2)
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
                seen[cachekey]=(f["captured_at_utc"],values,approved)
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
                    shapes={}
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
                                    shape=(row["start_address"],row["requested_count"])
                                    if not intersect(*shape): continue
                                    if not lo<=row["captured_at_utc"]<hi: continue
                                    old=shapes.get(shape)
                                    if old is None or (row["captured_at_utc"],row["frame_id"])>(old["captured_at_utc"],old["frame_id"]):
                                        shapes[shape]=row
                        except DiscoveryGap as exc:
                            window_errors+=1
                            counters["discovery_gaps"]+=1
                            emit("BULK_WINDOW_GAP",device=did,lo=t,hi=stop,reason=str(exc))
                        t=stop
                    if len(shapes)>MAX_SHAPES_PER_WINDOW:
                        raise ValueError("Shape limit exceeded; partial audit")
                    for shape_index,row in enumerate(shapes.values(),1):
                        budget()
                        c.execute("START TRANSACTION READ ONLY")
                        try:
                            if capture(did,row["frame_id"]) is None:
                                window_errors+=1
                        except Exception as exc:
                            if not timeout_error(exc): raise
                            window_errors+=1
                            counters["capture_sql_timeouts"]+=1
                            emit("BULK_FRAME_REJECTED",device=did,frame=row["frame_id"],reason="SQL timeout",code=exc.args[0])
                        finally:
                            db.rollback()
                        if shape_index%32==0:
                            emit("BULK_PROGRESS",stage="verify_frames",device=did,window=i+1,
                                 done=shape_index,total=len(shapes),elapsed=round(time.monotonic()-begun,1))
                    counters["completed_device_windows"]+=1
                    if window_errors: counters["device_windows_with_gaps"]+=1
                    emit("BULK_PROGRESS",stage="sample_windows",device=did,done=i+1,total=len(windows),
                         lo=lo,hi=hi,shapes=len(shapes),gaps=window_errors,
                         elapsed=round(time.monotonic()-begun,1))
            done=not counters["device_windows_with_gaps"]
    finally:
        db.close()
        for a in PENDING:
            for did in (1,2):
                s=stats[did,a]
                state=latest.get((did,a),"not_found" if done else "not_attempted")
                emit("BULK_REGISTER",address=a,device=did,latest_lookup=state,
                     latest=latest_detail.get((did,a)),active_fields=sorted(active[did,a]),
                     observation_class=classify(state,s),audit_complete=done,**s.report())
        emit("BULK_SUMMARY",complete=done,targets=len(PENDING),device_rows=2*len(PENDING),
             observed_device_addresses=len(latest),expected_device_windows=2*len(windows),exhaustive_archive=False,
             elapsed=round(time.monotonic()-begun,1),semantic_approval=False,**counters)
        print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nBULK_REGISTER_AUDIT="+("COMPLETE" if done else "INCOMPLETE"),flush=True)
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
