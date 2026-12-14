#!/usr/bin/env python3
"""Targeted V166 #309/#311/#316: stored SOH/PF evidence and balance algebra.

No new hardware traffic, writes, broad wire replay, or physical certification.
Each selected record is checked independently; no atomic cross-field claim.
"""
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal as D, InvalidOperation
import json
from standalone import app as m
from standalone.archive_integrity import selected_words
from standalone.paired_snapshot import balance_flows
from standalone.energy_common_window import estimate_window

MODULES={f"p3_{253+19*i:04d}":10048+38*i for i in range(20)}
VOLTAGE=[f"p3_{i:04d}" for i in (162,163,164)]
INTERNAL_I=[f"p3_{i:04d}" for i in (170,171,172)]
INTERNAL_P=[f"p3_{i:04d}" for i in (165,166,167)]
EXTERNAL_I=[f"p3_{i:04d}" for i in (173,174,175)]
EXTERNAL_P=[f"p3_{i:04d}" for i in (176,177,178)]


def emit(tag, **data):
    print(tag,json.dumps(data,default=str,ensure_ascii=False),flush=True)


def number(v):
    try:
        n=D(str(v))
        return n if n.is_finite() else None
    except (InvalidOperation,TypeError,ValueError):
        return None


def state(r,unit,addresses=None,limit=120,lo=None,hi=None):
    if not r or r.get("observed_at_utc") is None:
        return "missing"
    if (not r.get("physical_verified") or not r.get("binding_active") or
        r.get("binding_fc")!=3 or r.get("unit")!=unit or
        not r.get("evidence_frame_id") or not r.get("evidence_poll_id") or
        not r.get("evidence_mapping_revision")):
        return "unverified"
    if addresses is not None and selected_words(r)!=addresses:
        return "binding_mismatch"
    v=number(r.get("value_decimal"))
    if v is None or (lo is not None and v<lo) or (hi is not None and v>hi):
        return "invalid"
    age=r.get("age_seconds")
    if type(age) is not int or age<0:
        return "invalid_time"
    return "fresh" if age<=limit else "archived"


def evidence(r,s):
    return dict(state=s, value=r.get("value_decimal") if s in ("fresh","archived") else None,
                observed_at_utc=r.get("observed_at_utc"),age_s=r.get("age_seconds"),
                frame_id=r.get("evidence_frame_id"),poll_id=r.get("evidence_poll_id"),
                addresses=selected_words(r),binding_active=bool(r.get("binding_active")),
                revision=r.get("evidence_mapping_revision"))


def ct_context(slot,by_key,group,ikeys,pkeys,pf):
    keys=VOLTAGE+ikeys+pkeys
    records=[by_key.get(k,{}) for k in keys]
    states=[state(r,u) for r,u in zip(records,["V"]*3+["A"]*3+["W"]*3)]
    item=dict(slot=slot,group=group,states=dict(zip(keys,states)),
              pf_context_same_frame=False,ratio_candidate_pct=None,
              physical_boundary_verified=False,sign_verified=False)
    if all(s=="fresh" for s in states):
        frames={(r["evidence_frame_id"],r["evidence_poll_id"],r["observed_at_utc"]) for r in records}
        same=len(frames)==1
        item["same_frame"]=same
        if same:
            pf_identity=(pf.get("evidence_frame_id"),pf.get("evidence_poll_id"),pf.get("observed_at_utc"))
            item["pf_context_same_frame"]=(state(pf,"%",[621],lo=0,hi=100)=="fresh" and pf_identity in frames)
            u,i,p=([number(r["value_decimal"]) for r in records[n:n+3]] for n in (0,3,6))
            apparent=sum((v*abs(a) for v,a in zip(u,i)),D(0))
            active=sum(p,D(0))
            item.update(voltages=u,currents=i,powers=p,apparent_candidate_va=apparent,
                        active_candidate_w=active,
                        ratio_candidate_pct=abs(active)*100/apparent if apparent>0 and min(u)>=0 else None)
    emit("PF_CT_CONTEXT",**item)


def check(condition,name):
    if not condition:
        raise AssertionError(name)


def formula_cases():
    # Exact kWh or kW directional algebra. Negative residuals are retained.
    cases=[
        ("balanced", (5,6,2,1,1,1,0,0), D(8),D(8),D(0)),
        ("gen_input", (2,5,0,1,1,0,4,0), D(7),D(6),D(1)),
        ("gen_reverse_negative_residual", (1,4,0,1,2,0,0,1), D(3),D(6),D(-3)),
    ]
    names=("pv","load","battery_discharge","battery_charge","grid_import","grid_export","generator_input","generator_reverse")
    for label,values,inc,out,res in cases:
        got=balance_flows(**dict(zip(names,map(D,values))))
        check(got==dict(incoming=inc,outgoing=out,residual=res),label)
        emit("BALANCE_FORMULA",case=label,**got,physical_loss_verified=False)
    for invalid in (None,D(-1),D("NaN")):
        args=dict(zip(names,map(D,cases[0][1])))
        args["grid_import"]=invalid
        try:
            balance_flows(**args)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid magnitude accepted")
    lo=datetime(2026,1,1)
    hi=lo+timedelta(seconds=36)
    # Opposing battery branch flows cancel before the split. No double count
    # of master GEN or master external CT. A gap is not zero energy.
    powers={(1,"pv"):2,(2,"pv"):1,(1,"load"):3,(2,"load"):2,
            (1,"battery"):2,(2,"battery"):-2,(1,"grid"):1,(2,"grid"):1,
            (1,"external_ct"):2,(1,"generator"):1}
    streams={k:[(lo,D(v)),(hi,D(v))] for k,v in powers.items()}
    for boundary in ("native_branch_sum","master_external_ct"):
        r=estimate_window(streams,lo,hi,site_grid=boundary)
        check(r["covered_seconds"]==36 and r["net"]["battery"]["positive_kwh"]==0
              and r["net"]["battery"]["negative_kwh"]==0 and r["incoming_kwh"]==D(".06")
              and r["outgoing_kwh"]==D(".05") and r["balance_residual_kwh"]==D(".01")
              and r["physical_loss_verified"] is False,boundary)
        emit("BALANCE_COMMON_WINDOW",boundary=boundary,covered_s=r["covered_seconds"],
             incoming=r["incoming_kwh"],outgoing=r["outgoing_kwh"],residual=r["balance_residual_kwh"],
             physical_loss_verified=False)
        missing=estimate_window({k:v for k,v in streams.items() if k!=(1,"generator")},lo,hi,site_grid=boundary)
        check(missing["covered_seconds"]==0 and missing["balance_residual_kwh"] is None,"GEN gap")
    print("BALANCE_FORMULAS=PASS",flush=True)


def main():
    formula_cases()
    with m.app.app_context():
        devices=m.parallel_registered_devices()
        if [(d["id"],d["slot_no"],d["device_key"],d["modbus_address"]) for d in devices]!=[(1,1,"deye_inverter_1",1),(2,2,"deye_inverter_2",2)] or any(
            d["kind"]!="inverter" or d["model"]!="SUN-20K-SG05LP3-EU-SM2" or d["member_verified"]!=1 or d["transport_verified"]!=1 for d in devices):
            raise ValueError("Expected verified device pair")
        for d in devices:
            slot=d["slot_no"]
            records=m.latest_modbus_fields(d["id"])
            by_key={r["field_key"]:r for r in records}
            check(len(by_key)==len(records),"duplicate catalog key")
            check(set(MODULES)|{"p3_0157","p3_0180","p3_0142","p3_0143","p3_0195"}<=set(by_key),"catalog incomplete")
            summary=Counter()
            for k,address in MODULES.items():
                r=by_key[k]
                s=state(r,"%",[address],600,D("0.000001"),100)
                summary[s]+=1
                emit("SOH_MODULE",slot=slot,key=k,catalog_address=address,**evidence(r,s))
            derived=by_key["p3_0157"]
            signal=m.current_selected_signal_rows(d["id"],("battery_soh",))
            report=[]
            for r in signal:
                v=number(r.get("value_decimal"))
                report.append(dict(value=v,unit=r.get("unit"),quality=r.get("quality"),
                    source=r.get("ingest_source"),observed_at_utc=r.get("observed_at_utc"),
                    register_verified=r.get("register_verified"),
                    eligible_numeric=bool(r.get("register_verified") and r.get("unit")=="%" and v is not None and 0<v<=100)))
            emit("SOH_SCOPE",slot=slot,module_counts=dict(summary),derived_catalog_flag=bool(derived.get("derived")),
                 derived_addresses=selected_words(derived),derived_record_present=derived.get("observed_at_utc") is not None,
                 system_signal_records=report,system_soh_verified=False,capacity_weighted_soh_verified=False)
            pf=by_key["p3_0180"]
            s=state(pf,"%",[621],lo=0,hi=100)
            emit("PF_REPORT",slot=slot,**evidence(pf,s),physical_pf_verified=False,
                 applicable_to_system=False)
            ct_context(slot,by_key,"internal_ct",INTERNAL_I,INTERNAL_P,pf)
            if slot==1:
                ct_context(slot,by_key,"master_external_ct",EXTERNAL_I,EXTERNAL_P,pf)
            else:
                emit("PF_CT_CONTEXT",slot=slot,group="external_ct",state="excluded_slave_external_ct")
            for k in ("p3_0142","p3_0143","p3_0195"):
                r=by_key[k]
                emit("LOSS_CATALOG",slot=slot,key=k,name=r["field_name"],unit=r["unit"],
                     active=bool(r.get("binding_active")),record_present=r.get("observed_at_utc") is not None,
                     selected_addresses=selected_words(r),physical_loss_verified=False)
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("V166_SOH_PF_BALANCE_INVENTORY=COMPLETE G7=OPEN")

if __name__=="__main__":
    main()
