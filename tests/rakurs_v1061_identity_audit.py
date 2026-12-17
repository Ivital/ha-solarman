"""V1061: read-only historical identity evidence around exact V1060 frames."""
from collections import Counter, defaultdict
from datetime import timedelta
from hashlib import sha256
import json
import time
from standalone import app
from standalone.decoder_worker import FRAME_SQL, verified_frame, identity_for
from standalone.verified_decode import parse_json, approved_identity_variants, rule_revision

# Exact frame list from V1060; all missing cases and five historical PF cases.
GROUPS = {
    "incomplete": (247,251,290,294,69139,69143,69156,69162,69182,69186,
        188395,188403,188404,188406,188407,188410,188411,188416,188420,
        188459,188463,507040,711512,711544,711547,711563,711564,711568,
        711581,711582,711613,839059,839071,839091,839112,839115,839120,
        839123,839124,839157,1335288,1335292,1335296,1335297,1335323),
    "not_approved": (1271477,1271506,1271534,1271538),
    "old_pf": (12642,12814,12900,13158,14360),
}
HORIZON = 86400
CHECKPOINT = 1619199
assert sum(map(len,GROUPS.values())) == 54

def emit(label, **kwargs):
    print(label,json.dumps(kwargs,default=str,sort_keys=True,ensure_ascii=False),flush=True)

def profile_digest(values):
    return sha256(json.dumps(values,sort_keys=True,separators=(",",":")).encode()).hexdigest()

def frame(c,fid,cache):
    if fid not in cache:
        c.execute(FRAME_SQL+"WHERE f.id=%s",(fid,))
        raw=c.fetchone()
        if not raw:
            raise ValueError("Missing physical frame: "+str(fid))
        cache[fid]=verified_frame(c,raw)
    return cache[fid]

def check_source(source,target,address,stamp):
    if (source["device_id"],source["slave_id"],source["serial_number"]) != (
            target["device_id"],target["slave_id"],target["serial_number"]):
        raise ValueError("Identity source differs from target device")
    if source["function_code"]!=3 or source["captured_at_utc"]!=stamp:
        raise ValueError("Identity timestamp/function mismatch")
    off=address-source["start_address"]
    if not 0<=off<len(source["words"]):
        raise ValueError("Missing identity word in source frame")
    return source["words"][off]

def nearby(c,target,address,direction,cache):
    stamp=target["captured_at_utc"]
    before=direction=="before"
    lo,hi=(stamp-timedelta(seconds=HORIZON),stamp) if before else (stamp,stamp+timedelta(seconds=HORIZON))
    order="DESC" if before else "ASC"
    # Explicit bounded indexed range; only nearest qualifying raw observation.
    c.execute("SELECT frame_id,observed_at_utc,raw_uint16 FROM rakurs_modbus_register_samples "
        "WHERE device_id=%s AND function_code=3 AND register_address=%s "
        "AND observed_at_utc BETWEEN %s AND %s AND quality='good' "
        "AND ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
        "ORDER BY observed_at_utc "+order+",poll_id "+order+",frame_id "+order+" LIMIT 1",
        (target["device_id"],address,lo,hi))
    row=c.fetchone()
    if not row:
        return None
    source=frame(c,row["frame_id"],cache)
    val=check_source(source,target,address,row["observed_at_utc"])
    if val!=row["raw_uint16"]:
        raise ValueError("Raw/ADU identity mismatch")
    return dict(frame=source["frame_id"],at=source["captured_at_utc"],
        age_seconds=(source["captured_at_utc"]-stamp).total_seconds(),value=val)

def public_words(values):
    # Serial-number words are compared locally, never emitted.
    return {k:("<redacted>" if 3<=int(k)<=7 else v) for k,v in values.items()}

def analyze():
    db=app.open_db()
    t0=time.monotonic()
    totals=Counter()
    try:
        with db.cursor() as c:
            c.execute("SET SESSION MAX_EXECUTION_TIME=5000")
            c.execute("SET SESSION TRANSACTION READ ONLY")
            c.execute("START TRANSACTION READ ONLY")
            c.execute("SELECT b.*,f.field_key FROM rakurs_decoder_bindings b "
                "JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                "JOIN rakurs_parallel_members m ON m.device_id=d.id "
                "WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' "
                "AND m.member_verified=1 AND m.transport_verified=1 ORDER BY b.device_id,b.field_id")
            profiles=defaultdict(dict)
            pf_bindings={}
            for b in c.fetchall():
                if b["device_id"] not in (1,2):
                    continue
                base=parse_json(b["identity_words_json"])
                rule=parse_json(b["rule_json"])
                if rule_revision(rule,base,b["serial_number"],b["function_code"],
                     b["start_address"],b["word_count"])!=b["mapping_revision"]:
                    raise ValueError("Base revision inconsistent")
                for ident in (base,*(v for v,_ in approved_identity_variants(b))):
                    key=profile_digest(ident)
                    p=profiles[b["device_id"]].setdefault(key,dict(words=ident,fields=set()))
                    p["fields"].add(b["field_key"])
                if b["field_key"]=="p3_0180":
                    pf_bindings[b["device_id"]]=b
            if set(profiles)!={1,2} or 2 not in pf_bindings:
                raise ValueError("Expected two physical devices and PF binding")
            for d,pp in profiles.items():
                for key,p in pp.items():
                    emit("V1061_PROFILE",device=d,profile=key,words=public_words(p["words"]),fields=sorted(p["fields"]))
            db.rollback()
            emit("V1061_SCOPE",frames=54,horizon_seconds=HORIZON,checkpoint=CHECKPOINT,
                 future_observations_diagnostic_only=True,mode="read_only")
            for group,ids in GROUPS.items():
                for fid in ids:
                    c.execute("START TRANSACTION READ ONLY")
                    try:
                        cache={}
                        target=frame(c,fid,cache)
                        if target["poll_id"]>CHECKPOINT:
                            raise ValueError("Target exceeds V1059 checkpoint")
                        d=target["device_id"]
                        if d not in profiles or target["slave_id"]!=d:
                            raise ValueError("Unexpected physical target")
                        pp=profiles[d]
                        addresses={int(k) for p in pp.values() for k in p["words"]}
                        strict=identity_for(c,target,addresses)
                        prev={};nxt={};brackets={}
                        for a in sorted(addresses):
                            k=str(a)
                            x=nearby(c,target,a,"before",cache)
                            y=nearby(c,target,a,"after",cache)
                            if x:prev[k]=x["value"]
                            if y:nxt[k]=y["value"]
                            brackets[k]={"before":x,"after":y}
                        def matches(values):
                            return sorted(key for key,p in pp.items()
                                if all(values.get(k)==v for k,v in p["words"].items()))
                        before_matches=matches(prev)
                        after_matches=matches(nxt)
                        strict_matches=matches(strict)
                        agreement=sorted(set(before_matches)&set(after_matches))
                        missing_before=sorted(addresses-{int(k) for k in prev})
                        missing_after=sorted(addresses-{int(k) for k in nxt})
                        differing=sorted(int(k) for k in prev.keys()&nxt.keys() if prev[k]!=nxt[k])
                        if strict_matches:
                            status="strict_identity_approved"
                        elif agreement and not differing and not missing_before and not missing_after:
                            status="matching_brackets_review_required"
                        elif missing_before and after_matches:
                            status="future_only_review_required"
                        elif differing:
                            status="identity_transition_or_mixed_observation"
                        elif before_matches or after_matches:
                            status="one_sided_or_partial_review_required"
                        else:
                            status="no_approved_profile_in_brackets"
                        totals[group,status]+=1
                        comparisons=[]
                        for key,p in pp.items():
                            comparisons.append(dict(profile=key,
                                strict_missing=sorted(int(k) for k in p["words"] if k not in strict),
                                strict_differing=sorted(int(k) for k,v in p["words"].items() if k in strict and strict[k]!=v),
                                before_differing=sorted(int(k) for k,v in p["words"].items() if k in prev and prev[k]!=v),
                                after_differing=sorted(int(k) for k,v in p["words"].items() if k in nxt and nxt[k]!=v)))
                        # Explicitly redact device serial words from public diagnostic output.
                        for k,pair in brackets.items():
                            if 3<=int(k)<=7:
                                for side in ("before","after"):
                                    if pair[side]:pair[side]["value"]="<redacted>"
                        emit("V1061_FRAME",group=group,frame=fid,poll=target["poll_id"],device=d,
                            at=target["captured_at_utc"],status=status,strict_matches=strict_matches,
                            before_matches=before_matches,after_matches=after_matches,
                            shared_profiles=agreement,missing_before=missing_before,missing_after=missing_after,
                            differing_addresses=differing,strict_words=public_words(strict),
                            comparisons=comparisons,brackets=brackets)
                        if group=="old_pf":
                            b=pf_bindings[d]
                            c.execute("SELECT mapping_revision,frame_id,poll_id FROM rakurs_decoded_evidence "
                                "WHERE device_id=%s AND field_id=%s AND observed_at_utc=%s",
                                (d,b["field_id"],target["captured_at_utc"]))
                            evidence=c.fetchone()
                            emit("V1061_PF",frame=fid,device=d,evidence=evidence,
                                approved_revisions=[b["mapping_revision"],*(r for _,r in approved_identity_variants(b))],
                                old_revision_approved=False,write_authorized=False)
                    finally:
                        db.rollback()
                    emit("V1061_PROGRESS",processed=sum(totals.values()),total=54,elapsed=round(time.monotonic()-t0,2))
            emit("V1061_SUMMARY",frames=sum(totals.values()),counts={"|".join(k):v for k,v in sorted(totals.items())},
                elapsed=round(time.monotonic()-t0,2),automatic_write_authorized=False,
                future_evidence_is_not_historical_authorization=True)
            print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nV1061_IDENTITY_AUDIT=COMPLETE")
    finally:
        db.close()

if __name__=="__main__":
    analyze()
