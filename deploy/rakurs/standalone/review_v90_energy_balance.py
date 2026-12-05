"""V90 physical energy-balance diagnostics, never an aggregate certification.

Read existing wire-verified frames only. Compare local AC identities within
one frame; pair distinct inverter frames for diagnostic phase hypotheses.
No polling, no changes to mappings, no history writes, no checkpoint reset.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left,bisect_right
from collections import Counter
from datetime import timedelta
from itertools import permutations
from statistics import median
from zoneinfo import ZoneInfo

from .review_v88_4_evidence import ac_reports,words_for,emit,read_rows
from .decoder_worker import connect,FRAME_SQL,verified_frame

EXPECTED={1:("2603200763",1),2:("2509010154",2)}
LIMIT=1600
AC_GROUPS=("grid","output","load","internal_ct","external_ct","ups","gen_port")

def signed16(word):
    return word-65536 if word>=32768 else word

def stats(values):
    values=list(values)
    if not values:return {"n":0}
    ordered=sorted(abs(v) for v in values)
    return dict(n=len(values),mean=round(sum(values)/len(values),3),
                mae=round(sum(ordered)/len(ordered),3),
                median_abs=round(median(ordered),3),
                p95_abs=round(ordered[(95*len(ordered)+99)//100-1],3),
                max_abs=round(ordered[-1],3),exact=sum(v==0 for v in values))

def pairs(left,right,seconds=30):
    """Deterministic nearest one-to-one pairs, never reuse observations."""
    left=sorted(left,key=lambda f:(f["stamp"],f["frame_id"]))
    right=sorted(right,key=lambda f:(f["stamp"],f["frame_id"]))
    times=[f["stamp"] for f in right]
    delta=timedelta(seconds=seconds)
    edges=[]
    for i,a in enumerate(left):
        for j in range(bisect_left(times,a["stamp"]-delta),bisect_right(times,a["stamp"]+delta)):
            lag=abs((times[j]-a["stamp"]).total_seconds())
            edges.append((lag,i,j))
    seen_l=set()
    seen_r=set()
    result=[]
    for lag,i,j in sorted(edges):
        if i in seen_l or j in seen_r:continue
        seen_l.add(i);seen_r.add(j)
        result.append((left[i],right[j],lag))
    return sorted(result,key=lambda row:row[0]["stamp"])

def ac_row(frame):
    data=ac_reports(frame)
    if data is None:return None
    if any(abs(v)>120000 for group in AC_GROUPS for v in data[group]):return None
    pv=data["pv_input_words"]
    if pv is None or any(v>22000 for v in pv[:2]):return None
    return dict(data,stamp=frame["captured_at_utc"],frame_id=frame["frame_id"],pv_w=sum(pv[:2]))

def battery_row(frame):
    # These are raw reports, not a certified shared battery measurement.
    # Only calculate V*I when both words are in this very same response.
    w=words_for(frame,[590,591,594])
    if w is None:return None
    p,i1,i2=map(signed16,w)
    if abs(p)>30000 or max(abs(i1),abs(i2))>30000:return None
    result=dict(stamp=frame["captured_at_utc"],frame_id=frame["frame_id"],
                power_w=p,current_591_a=i1/100,current_594_a=i2/100)
    state=battery_state_row(frame)
    if state is not None:
        result.update(volts=state["volts"],soc=state["soc"],
                      vi_591_w=state["volts"]*i1/100,
                      vi_594_w=state["volts"]*i2/100,
                      vi_sum_w=state["volts"]*(i1+i2)/100)
    return result

def battery_state_row(frame):
    w=words_for(frame,[587,588])
    if w is None:return None
    v,soc=w
    if not 4000<=v<=8000 or not 0<=soc<=100:return None
    return dict(stamp=frame["captured_at_utc"],frame_id=frame["frame_id"],volts=v/100,soc=soc)

def phase_scores(matched,group):
    # Phase permutation is a diagnostic hypothesis only. No rewiring or map changes.
    return sorted([dict(order="".join(str(i+1) for i in perm),
                  **stats(a[group][i]-b[group][j] for a,b,_ in matched for i,j in enumerate(perm)))
                   for perm in permutations(range(3))],key=lambda r:(r.get("mae",float("inf")),r["order"]))

def read_frames(cur,d,kind,since,now,limit):
    if kind=="ac":
        anchor="p3_0184";lower=604;upper=709
    elif kind=="battery":
        anchor="p3_0156";lower=590;upper=595
    elif kind=="battery_state":
        anchor="p3_0155";lower=587;upper=589
    else:raise ValueError("Invalid frame kind")
    # Current approved evidence anchors the device/identity and mapping;
    # verified_frame independently checks bytes/CRC and raw archive metadata.
    sql=FRAME_SQL+(
        "JOIN rakurs_decoded_evidence e ON e.device_id=p.device_id AND e.poll_id=p.id "
        "AND e.frame_id=f.id AND e.observed_at_utc=f.captured_at_utc "
        "JOIN rakurs_decoder_bindings b ON b.device_id=e.device_id AND b.field_id=e.field_id "
        "AND b.mapping_revision=e.mapping_revision AND b.enabled=1 "
        "JOIN rakurs_modbus_fields k ON k.id=b.field_id "
        "WHERE p.device_id=%s AND p.slave_id=%s AND b.serial_number=%s AND k.field_key=%s "
        "AND p.quality='good' AND f.status='ok' AND f.function_code=3 "
        "AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
        "AND f.start_address<=%s AND f.start_address+f.requested_count>=%s "
        "AND f.captured_at_utc BETWEEN %s AND %s "
        "ORDER BY f.captured_at_utc DESC,f.id DESC LIMIT %s")
    raw=read_rows(cur,sql,(d["id"],d["modbus_address"],d["serial_number"],anchor,lower,upper,since,now,limit+1))
    truncated=len(raw)>limit
    result=[];rejected=0
    for item in reversed(raw[:limit]):
        frame=verified_frame(cur,item)
        if frame["device_id"]!=d["id"] or frame["slave_id"]!=d["modbus_address"] or frame["serial_number"]!=d["serial_number"]:
            raise ValueError("Physical identity mismatch")
        row={"ac":ac_row,"battery":battery_row,"battery_state":battery_state_row}[kind](frame)
        if row is None:rejected+=1
        else:result.append(row)
    emit("FRAME_COVERAGE",slot=d["slot_no"],frame_kind=kind,accepted=len(result),rejected=rejected,
         truncated=truncated,first=result[0]["stamp"] if result else None,last=result[-1]["stamp"] if result else None)
    return result

def grid_regime(a,b):
    x,y=a["grid"][3],b["grid"][3]
    if x>=100 and y>=100:return "both_import_reports"
    if x<=-100 and y<=-100:return "both_export_reports"
    if abs(x)<100 and abs(y)<100:return "both_near_zero"
    return "mixed_reports"

def battery_regime(a,b):
    x,y=a["power_w"],b["power_w"]
    if x>=100 and y>=100:return "both_positive"
    if x<=-100 and y<=-100:return "both_negative"
    if abs(x)<100 and abs(y)<100:return "both_near_zero"
    return "mixed_reports"

def report(ac,bat,state=None):
    state=state if state is not None else {1:[],2:[]}
    for slot in (1,2):
        rows=ac[slot];battery=bat[slot]
        emit("LOCAL_AC",slot=slot,identity=stats(r["local_balance_w"] for r in rows),
             grid_vs_external_ct=stats(r["grid"][3]-r["external_ct"][3] for r in rows),
             phase_residuals={k:stats(r[k+"_phase_residual_w"] for r in rows) for k in AC_GROUPS},
             pv_nonzero=sum(r["pv_w"]>=100 for r in rows),
             latest=rows[-1] if rows else None)
        emit("LOCAL_BATTERY",slot=slot,power_signs=dict(Counter("positive" if r["power_w"]>=100 else "negative" if r["power_w"]<=-100 else "near_zero" for r in battery)),
             p_minus_vi_591=stats(r["power_w"]-r["vi_591_w"] for r in battery if "vi_591_w" in r),
             p_minus_vi_594=stats(r["power_w"]-r["vi_594_w"] for r in battery if "vi_594_w" in r),
             p_minus_vi_sum=stats(r["power_w"]-r["vi_sum_w"] for r in battery if "vi_sum_w" in r),
             complete_vi_frames=sum("vi_sum_w" in r for r in battery),
             latest=battery[-1] if battery else None)
    matched=pairs(ac[1],ac[2])
    matched_bat=pairs(bat[1],bat[2])
    matched_state=pairs(state[1],state[2])
    emit("BATTERY_STATE_PAIR",pairs=len(matched_state),lag_seconds=stats(l for _,_,l in matched_state),
         voltage_difference_v=stats(a["volts"]-b["volts"] for a,b,_ in matched_state),
         soc_difference_pct=stats(a["soc"]-b["soc"] for a,b,_ in matched_state),
         latest_by_slot={slot:state[slot][-1] if state[slot] else None for slot in (1,2)})
    emit("PAIR_COVERAGE",frame_kind="ac",pairs=len(matched),unpaired_slot1=len(ac[1])-len(matched),
         unpaired_slot2=len(ac[2])-len(matched),lag_seconds=stats(lag for _,_,lag in matched))
    emit("PAIR_COVERAGE",frame_kind="battery",pairs=len(matched_bat),unpaired_slot1=len(bat[1])-len(matched_bat),
         unpaired_slot2=len(bat[2])-len(matched_bat),lag_seconds=stats(lag for _,_,lag in matched_bat))
    for regime in sorted({grid_regime(a,b) for a,b,_ in matched}):
        rows=[(a,b,l) for a,b,l in matched if grid_regime(a,b)==regime]
        emit("AC_PAIR_REGIME",regime=regime,n=len(rows),
             report_difference_w={k:stats(a[k][3]-b[k][3] for a,b,_ in rows) for k in AC_GROUPS},
             phase_hypotheses={k:phase_scores(rows,k) for k in ("grid","external_ct","internal_ct","output","load")},
             summed_local_residual_w=stats(a["local_balance_w"]+b["local_balance_w"] for a,b,_ in rows))
    for regime in sorted({battery_regime(a,b) for a,b,_ in matched_bat}):
        rows=[(a,b,l) for a,b,l in matched_bat if battery_regime(a,b)==regime]
        emit("BATTERY_PAIR_REGIME",regime=regime,n=len(rows),
             power_difference_w=stats(a["power_w"]-b["power_w"] for a,b,_ in rows))
    # A four-frame comparison is only approximate, never simultaneous.
    # Pair AC and battery within each inverter first, then match AC pairs;
    # require the entire four-frame span <=30 s and never reuse a sample.
    by_slot={}
    for slot in (1,2):
        by_slot[slot]={a["frame_id"]:b for a,b,_ in pairs(ac[slot],bat[slot])}
    candidates=[]
    for a,b,_ in matched:
        ba=by_slot[1].get(a["frame_id"]);bb=by_slot[2].get(b["frame_id"])
        if not ba or not bb:continue
        stamps=[r["stamp"] for r in (a,b,ba,bb)]
        span=(max(stamps)-min(stamps)).total_seconds()
        if span>30:continue
        pv=a["pv_w"]+b["pv_w"]
        power=ba["power_w"]+bb["power_w"]
        grid=a["grid"][3]+b["grid"][3]
        load=a["load"][3]+b["load"][3]
        candidates.append((grid_regime(a,b),battery_regime(ba,bb),pv+power+grid-load,span,pv,power,grid,load))
    emit("FOUR_FRAME_HYPOTHESIS",n=len(candidates),span_seconds=stats(r[3] for r in candidates),
         residual_w=stats(r[2] for r in candidates),physical_aggregate_verified=False)
    for regime in sorted({(r[0],r[1]) for r in candidates}):
        subset=[r for r in candidates if (r[0],r[1])==regime]
        emit("FOUR_FRAME_REGIME",grid=regime[0],battery=regime[1],n=len(subset),
             residual_w=stats(r[2] for r in subset),pv_w=stats(r[4] for r in subset),
             battery_w=stats(r[5] for r in subset),grid_w=stats(r[6] for r in subset),load_w=stats(r[7] for r in subset))
    emit("AGGREGATE_DECISION",state="physical_scope_unconfirmed",phase_mapping_changed=False,
         site_total_verified=False,requires_external_meter_or_controlled_physical_validation=True)

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--hours",type=int,default=24,choices=range(1,25))
    ap.add_argument("--limit",type=int,default=LIMIT,choices=range(1,LIMIT+1))
    args=ap.parse_args()
    db=connect()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION READ ONLY")
            now=read_rows(cur,"SELECT UTC_TIMESTAMP(6) AS t")[0]["t"]
            since=now-timedelta(hours=args.hours)
            emit("WINDOW",since_utc=since,until_utc=now,max_frames_per_kind_and_slot=args.limit)
            devices=read_rows(cur,"SELECT d.id,d.serial_number,m.slot_no,m.modbus_address "
                "FROM rakurs_devices d JOIN rakurs_parallel_members m ON m.device_id=d.id "
                "WHERE d.kind='inverter' AND m.member_kind='physical' AND m.member_verified=1 "
                "AND m.transport_verified=1 ORDER BY m.slot_no")
            if len(devices)!=2 or {d["slot_no"]:(d["serial_number"],d["modbus_address"]) for d in devices}!=EXPECTED:
                raise ValueError("Unexpected physical pair")
            ac={d["slot_no"]:read_frames(cur,d,"ac",since,now,args.limit) for d in devices}
            bat={d["slot_no"]:read_frames(cur,d,"battery",since,now,args.limit) for d in devices}
            state={d["slot_no"]:read_frames(cur,d,"battery_state",since,now,args.limit) for d in devices}
        db.rollback()
        report(ac,bat,state)
        if not all(ac.values()):
            raise ValueError("Missing coherent AC evidence")
        print("RAKURS_V90_BALANCE_DIAGNOSTIC=PASS MYSQL_WRITES=0 MODBUS_COMMANDS=0 CHECKPOINT_RESET=0",flush=True)
    finally:
        db.close()

if __name__=="__main__":main()
