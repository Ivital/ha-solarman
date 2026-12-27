"""Read-only day inventory for scheduled counter boundaries.

The calendar label is not a measurement timestamp. Only a complete physical
pair with seven independently decoded counters per device enters the ledger.
Ordinary samples support continuity; they never become scheduled boundaries.
No site sums or fallback energy are produced by this diagnostic reader.
"""
from collections import defaultdict
from datetime import datetime,timedelta
from decimal import Decimal
import re
from .counter_boundary_ledger import ledger,HOUR,WINDOW,common_balance
from .counter_estimates import (SITE_COUNTERS,SITE_COUNTER_BINDING_SQL,site_counter_binding_revisions,
    site_counter_rows_sql,site_counter_continuity_points,RATE_LIMIT_KW)
from .temporal_alignment import counter_value
from .paired_snapshot import physical_pair
from .verified_decode import approved_mapping_revisions,binding_offsets,decode_words,parse_json
from .modbus_wire import verify_read

METHOD="hour_boundary_counter_ledger_v1"
UID=re.compile(r"(v200h_([0-9]{10})_[0-9a-f]{32})_(0[12])")
STARTS=dict(zip(SITE_COUNTERS,(534,527,522,524,516,518,537)))
MAX_POINTS=10000
POLL_SQL="""SELECT p.id AS poll_id,p.poll_uid,p.device_id,p.slave_id,p.transport,
 p.status AS poll_status,p.quality,p.ingest_source,p.request_count,p.response_count,
 p.exception_count,fp.poll_id AS fingerprint,f.id AS frame_id,f.device_id AS frame_device,
 f.captured_at_utc,f.status AS frame_status,f.function_code,f.start_address,
 f.requested_count,f.request_bytes,f.response_bytes
 FROM rakurs_modbus_poll_runs p FORCE INDEX (ix_modbus_poll_device_time)
 LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id
 LEFT JOIN rakurs_modbus_frames f ON f.poll_id=p.id
 WHERE p.device_id=%s AND p.observed_at_utc BETWEEN %s AND %s
 AND p.poll_uid LIKE 'v200h!_%%' ESCAPE '!'
 ORDER BY p.observed_at_utc,p.id,f.id LIMIT 100"""
RAW_SQL="""SELECT register_address,raw_uint16,observed_at_utc,function_code,quality,ingest_source
 FROM rakurs_modbus_register_samples
 WHERE device_id=%s AND poll_id=%s AND frame_id=%s ORDER BY register_address LIMIT 44"""
EVIDENCE_SQL="""SELECT e.mapping_revision AS evidence_revision,e.observed_at_utc,
 s.signal_key,s.unit,m.value_decimal,m.quality AS sample_quality,
 m.ingest_source AS sample_source,fs.value_decimal AS field_value,
 fs.quality AS field_quality,fs.ingest_source AS field_source,
 cf.unit AS field_unit,b.*
 FROM rakurs_decoded_evidence e
 JOIN rakurs_signals s ON s.id=e.signal_id
 JOIN rakurs_samples m ON m.device_id=e.device_id AND m.signal_id=e.signal_id
 AND m.observed_at_utc=e.observed_at_utc
 JOIN rakurs_modbus_field_samples fs ON fs.device_id=e.device_id AND fs.field_id=e.field_id
 AND fs.observed_at_utc=e.observed_at_utc
 JOIN rakurs_modbus_fields cf ON cf.id=e.field_id
 JOIN rakurs_decoder_bindings b ON b.device_id=e.device_id AND b.field_id=e.field_id
 AND b.signal_id=e.signal_id AND b.enabled=1
 WHERE e.device_id=%s AND e.observed_at_utc=%s AND e.poll_id=%s AND e.frame_id=%s
 AND s.signal_key IN ("""+",".join(["%s"]*len(SITE_COUNTERS))+") LIMIT 8"


def qualify_frame(query,f,device):
    did=device["id"]
    at=f["captured_at_utc"]
    if (f["device_id"]!=did or f["frame_device"]!=did or f["slave_id"]!=device["modbus_address"]
            or f["poll_status"]!="complete" or f["quality"]!="good"
            or f["ingest_source"]!="rakurs_full_scan" or f["fingerprint"]!=f["poll_id"]
            or (f["request_count"],f["response_count"],f["exception_count"])!=(1,1,0)
            or (f["frame_status"],f["function_code"],f["start_address"],f["requested_count"])!=("ok",3,500,43)):
        raise ValueError("incomplete_physical_frame")
    raw=query(RAW_SQL,(did,f["poll_id"],f["frame_id"]))
    if ([r["register_address"] for r in raw]!=list(range(500,543)) or
        any((r["observed_at_utc"],r["function_code"],r["quality"],r["ingest_source"])!=
            (at,3,"good",f["ingest_source"]) for r in raw)):
        raise ValueError("raw_word_inventory")
    words=[r["raw_uint16"] for r in raw]
    verify_read(transport=f["transport"],slave=f["slave_id"],fc=3,address=500,count=43,
                status="ok",request=bytes(f["request_bytes"]),response=bytes(f["response_bytes"]),
                words=words,bits=[],wire_format="rtu" if f["transport"]=="gateway" else None)
    evidence=query(EVIDENCE_SQL,(did,at,f["poll_id"],f["frame_id"],*SITE_COUNTERS))
    if len(evidence)!=7 or {r["signal_key"] for r in evidence}!=set(SITE_COUNTERS):
        raise ValueError("incomplete_decoded_counter_inventory")
    values={}
    for r in evidence:
        key=r["signal_key"]
        rule=parse_json(r["rule_json"])
        if (r["serial_number"]!=device["serial_number"] or r["observed_at_utc"]!=at
            or r["function_code"]!=3 or r["start_address"]!=STARTS[key]
            or r["word_count"]!=2 or binding_offsets(r)!=[0,1]
            or rule.get("mode")!="numeric" or rule.get("signed") is not False
            or Decimal(str(rule.get("scale")))!=Decimal(".1")
            or Decimal(str(rule.get("offset","0")))!=0
            or r["evidence_revision"] not in approved_mapping_revisions(r)
            or r["sample_quality"]!="good" or r["field_quality"]!="good"
            or r["sample_source"]!="rakurs_verified_decoder" or r["field_source"]!="rakurs_verified_decoder"):
            raise ValueError("unqualified_counter_mapping")
        number,_,state=decode_words(words[STARTS[key]-500:STARTS[key]-498],rule)
        value=counter_value(r["value_decimal"],r["unit"])
        field=counter_value(r["field_value"],r["field_unit"])
        if state!="good" or number is None or value!=number or field!=number:
            raise ValueError("counter_wire_value_mismatch")
        values[key]=(value,r["evidence_revision"])
    return values


def read_day(query,devices,opening,closing,cutoff):
    if not HOUR<=closing-opening<=timedelta(hours=25):
        raise ValueError("Expected one calendar day")
    pair=physical_pair(devices)
    if pair is None:
        return {"method":METHOD,"state":"unavailable","reason":"unverified_physical_pair"}
    groups=defaultdict(list)
    rejected=[]
    points=defaultdict(list)
    end=min(cutoff,closing+WINDOW)
    if end>=opening:
        for did in pair:
            frames=query(POLL_SQL,(did,opening,end))
            if len(frames)>=100:
                raise ValueError("boundary_inventory_limit")
            for f in frames:
                m=UID.fullmatch(f["poll_uid"])
                if m is None:
                    rejected.append({"poll_id":f["poll_id"],"reason":"invalid_uid"})
                    continue
                groups[m[2]].append((m,f))
    accepted=[]
    for label,items in sorted(groups.items()):
        try:
            hour=datetime.strptime(label,"%Y%m%d%H")
            if not opening<=hour<=closing or len(items)!=2:
                raise ValueError("ambiguous_or_partial_boundary")
            if len({m[1] for m,f in items})!=1 or {(m[3],f["device_id"]) for m,f in items}!={("01",1),("02",2)}:
                raise ValueError("ambiguous_or_partial_pair")
            staged=[]
            for m,f in sorted(items,key=lambda item:item[0][3]):
                at=f["captured_at_utc"]
                if not isinstance(at,datetime) or not hour<=at<hour+WINDOW or at>cutoff:
                    raise ValueError("invalid_boundary_time")
                values=qualify_frame(query,f,pair[f["device_id"]])
                staged.append((f,values))
            if staged[1][0]["captured_at_utc"]<=staged[0][0]["captured_at_utc"]:
                raise ValueError("physical_pair_order")
        except (ValueError,TypeError,ArithmeticError,KeyError) as exc:
            rejected.append({"boundary":label,"reason":str(exc)})
            continue
        accepted.append({"boundary":hour,"batch":items[0][0][1],
                         "devices":[{"device_id":f["device_id"],"read_at":f["captured_at_utc"],
                                     "poll_id":f["poll_id"],"frame_id":f["frame_id"],
                                     "counters_kwh":{key:v for key,(v,_) in values.items()}}
                                    for f,values in staged]})
        for f,values in staged:
            for key,(v,rev) in values.items():
                points[f["device_id"],key].append((hour,f["captured_at_utc"],v,rev))
    reports=[]
    for did in pair:
        for key in SITE_COUNTERS:
            boundaries=points[did,key]
            ordinary=[]
            if len(boundaries)>1:
                revisions=site_counter_binding_revisions(query(SITE_COUNTER_BINDING_SQL,
                    (did,pair[did]["serial_number"],key)))
                if not revisions or any(rev not in revisions for _,_,_,rev in boundaries):
                    raise ValueError("boundary_counter_binding_changed")
                raw=query(site_counter_rows_sql(revisions),
                          (*revisions,did,boundaries[0][1],boundaries[-1][1],key,MAX_POINTS+1))
                if len(raw)>MAX_POINTS:
                    raise ValueError("ordinary_counter_inventory_limit")
                ordinary=site_counter_continuity_points(raw,revisions)
                # Original evidence revisions stay in the database. Only the
                # continuity comparison key is shared by same-rule variants.
                boundaries=[(label,at,value,revisions[0]) for label,at,value,rev in boundaries]
            result=ledger(opening,closing,cutoff,boundaries,ordinary,max_kw=RATE_LIMIT_KW.get(key))
            reports.append({"device_id":did,"slot":pair[did]["slot_no"],"signal_key":key,**result})
    return {"method":METHOD,"state":"available" if accepted else "no_boundary",
            "cutoff_utc":cutoff,"accepted_boundaries":accepted,"rejected_boundaries":rejected,
            "streams":reports,"common_balance":common_balance(reports),"aggregation_verified":False}
