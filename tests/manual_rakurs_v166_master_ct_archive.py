"""Read-only archive continuity and signed master external CT reports (not compliance)."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import re
from time import perf_counter


def emit(label, data):
    print(label, json.dumps(data, default=str, ensure_ascii=False), flush=True)


def run():
    from standalone.app import app, rows, parallel_registered_devices, latest_modbus_fields
    from standalone.paired_snapshot import physical_pair
    began=perf_counter()
    end=datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(minutes=2)
    start=end-timedelta(hours=6)
    keys={**{"p3_%04d"%n:"V" for n in range(162,165)},
          "p3_0169":"Hz", **{"p3_%04d"%n:"W" for n in range(176,180)}}
    with app.app_context():
        if physical_pair(parallel_registered_devices()) is None:
            raise RuntimeError("commissioned pair unavailable")
        for slot in (1,2):
            for row in latest_modbus_fields(slot):
                if row.get("group_name")!="Settings":
                    continue
                label=str(row.get("field_name",""))
                if row["field_key"]!="p3_0023" and not re.search(
                    r"zero.?export|export|feed.?in|work.?mode|energy.?pattern|sell|solar.?sell",label,re.I):
                    continue
                emit("SETTING",{"slot":slot,**{k:row.get(k) for k in
                      ("field_key","field_name","registers_json","value_decimal","value_text","unit",
                       "observed_at_utc","age_seconds","physical_verified","binding_active")}})
        # Current mapping only, not a wire CRC replay. Use frame and poll
        # identity, registered device, exact measurement timestamp and source.
        marks=",".join(["%s"]*len(keys))
        data=rows(
            "SELECT f.id AS frame_id,f.captured_at_utc AS at_utc,k.field_key,k.unit,s.value_decimal "
            "FROM rakurs_modbus_poll_runs p FORCE INDEX (ix_modbus_poll_device_time) "
            "STRAIGHT_JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id "
            "STRAIGHT_JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
            "STRAIGHT_JOIN rakurs_decoded_evidence e FORCE INDEX (fk_decoder_evidence_frame) "
            "ON e.frame_id=f.id AND e.poll_id=p.id AND e.device_id=p.device_id "
            "AND e.observed_at_utc=f.captured_at_utc "
            "STRAIGHT_JOIN rakurs_decoder_bindings b ON b.device_id=e.device_id AND b.field_id=e.field_id "
            "AND b.enabled=1 AND b.mapping_revision=e.mapping_revision AND b.signal_id <=> e.signal_id "
            "STRAIGHT_JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
            "STRAIGHT_JOIN rakurs_modbus_fields k ON k.id=e.field_id "
            "STRAIGHT_JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id AND s.field_id=e.field_id "
            "AND s.observed_at_utc=e.observed_at_utc "
            "WHERE p.device_id=1 AND p.observed_at_utc BETWEEN %s AND %s "
            "AND p.poll_uid LIKE 'v100p\\_%%' AND RIGHT(p.poll_uid,3)='_01' "
            "AND p.status='complete' AND p.quality='good' AND p.ingest_source='rakurs_full_scan' "
            "AND p.slave_id=1 AND p.request_count=p.response_count AND p.exception_count=0 "
            "AND f.status='ok' AND f.function_code=3 AND f.start_address=584 AND f.requested_count=125 "
            "AND f.captured_at_utc BETWEEN %s AND %s "
            "AND s.quality='good' AND s.ingest_source='rakurs_verified_decoder' AND s.value_decimal IS NOT NULL "
            "AND k.field_key IN ("+marks+") LIMIT 40001",
            (start,end,start,end,*keys))
    if len(data)>40000:
        raise RuntimeError("archive row bound exceeded")
    frames=defaultdict(dict)
    invalid=set()
    for r in data:
        fid=r["frame_id"]
        key=r["field_key"]
        if key in frames[fid] or r["unit"]!=keys[key]:
            invalid.add(fid)
        frames[fid][key]=r
    accepted=[]
    rejected=Counter()
    for fid,f in frames.items():
        if fid in invalid or set(f)!=set(keys):
            rejected["incomplete_or_duplicate"]+=1
            continue
        times={r["at_utc"] for r in f.values()}
        if len(times)!=1:
            rejected["unaligned"]+=1
            continue
        values=[Decimal(str(f["p3_%04d"%n]["value_decimal"])) for n in range(176,180)]
        if not all(v.is_finite() for v in values) or sum(values[:3])!=values[3]:
            rejected["invalid_or_residual"]+=1
            continue
        u=[Decimal(str(f["p3_%04d"%n]["value_decimal"])) for n in range(162,165)]
        hz=Decimal(str(f["p3_0169"]["value_decimal"]))
        if not all(v.is_finite() for v in (*u,hz)):
            rejected["invalid_voltage_frequency"]+=1
            continue
        state="voltage_present" if all(v>=180 for v in u) and 45<=hz<=55 else "outside_window"
        accepted.append((next(iter(times)),fid,values,state))
    accepted.sort()
    sign_counts=[Counter() for _ in range(4)]
    peak_negative=[None]*4
    peak_positive=[None]*4
    for _,_,v,_ in accepted:
        for i,p in enumerate(v):
            sign_counts[i]["negative" if p<0 else "positive" if p>0 else "zero"]+=1
            peak_negative[i]=p if peak_negative[i] is None else min(peak_negative[i],p)
            peak_positive[i]=p if peak_positive[i] is None else max(peak_positive[i],p)
    # No extrapolation to the window edges; no interpolation across gaps or
    # voltage state changes. 45 seconds is an audit support threshold only.
    support=0.0
    voltage_support=Counter()
    sign_support=[Counter() for _ in range(4)]
    gaps=0
    max_gap=0.0
    for a,b in zip(accepted,accepted[1:]):
        dt=(b[0]-a[0]).total_seconds()
        max_gap=max(max_gap,dt)
        if not 0<dt<=45 or a[3]!=b[3]:
            gaps+=1
            continue
        support+=dt
        voltage_support[a[3]]+=dt
        if a[3]=="voltage_present":
            for i,(p,q) in enumerate(zip(a[2],b[2])):
                sa="negative" if p<0 else "positive" if p>0 else "zero"
                sb="negative" if q<0 else "positive" if q>0 else "zero"
                sign_support[i][sa if sa==sb else "transition_or_unknown"]+=dt
    for i,label in enumerate(("L1","L2","L3","total")):
        emit("SIGNED_MASTER_CT",{"phase":label,"counts":sign_counts[i],
            "min_w":peak_negative[i],"max_w":peak_positive[i],
            "voltage_present_endpoint_agreement_seconds":sign_support[i],
            "physical_direction_verified":False})
    emit("CONTINUITY",{"start_utc":start,"end_utc":end,"rows":len(data),
        "frames":len(frames),"accepted":len(accepted),"rejected":dict(rejected),
        "supported_seconds":support,"unsupported_seconds":21600-support,
        "support_pct":support/216,"max_adjacent_gap_s":max_gap,"excluded_intervals":gaps,
        "voltage_endpoint_agreement_seconds":voltage_support,
        "support_gap_limit_s":45,"wire_crc_replayed":False,
        "continuous_compliance_established":False,"elapsed_s":round(perf_counter()-began,3)})
    print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0")
    if not accepted:
        raise RuntimeError("no complete master CT frames")
    print("MASTER_CT_ARCHIVE_CAPTURE=PASS")


if __name__=="__main__":
    run()
