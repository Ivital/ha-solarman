"""Diagnostic operating context for historical MPPT comparison.

Use the replay-guarded materialized common UTC5 site history, master external
CT only. Neither low export nor grid import proves an inverter was unconstrained.
Never infer SOC, BMS permission, grid voltage, or zero-export setpoint history
from the observed power flow.
"""
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
import math
from .site_history_materialized import decode
from .energy_period_rollup import utc_value

CT_BAND_KW=D("0.2")
BAT_IDLE_KW=D("0.25")
GEN_IDLE_KW=D("0.1")

def hourly_context(records):
    out={}
    for r in records:
        if not r.get("history_buckets"):continue
        data=decode(r)["master_external_ct"]
        by_hour={}
        for b in data:
            t=b["start"]
            if t.second or t.microsecond or t.minute%5 or b["end"]-t!=timedelta(minutes=5):continue
            hour=t.replace(minute=0)
            by_hour.setdefault(hour,[]).append(b)
        for hour,bs in by_hour.items():
            if len(bs)!=12 or [b["start"] for b in bs]!=[hour+timedelta(minutes=5*i) for i in range(12)] or any(b["state"]!="full" for b in bs):continue
            # Explicitly exclude the two-minute source bracket at the cutoff.
            if bs[-1]["end"]+timedelta(seconds=120)>utc_value(r["source_cutoff_utc"]):continue
            def extreme(ch,key):return [b["channels"][ch][key] for b in bs]
            def energy(ch,key):return float(sum((b["channels"][ch][key] for b in bs),D(0)))
            def near(ch,band):
                return all(-band<=v<=band for key in ("covered_min_kw","covered_max_kw") for v in extreme(ch,key))
            if not near("generator",GEN_IDLE_KW):
                state="generator_flow_observed"
            elif all(v>CT_BAND_KW for v in extreme("grid","covered_min_kw")):
                state="continuous_grid_import_observed"
            elif near("grid",CT_BAND_KW) and near("battery",BAT_IDLE_KW):
                state="near_zero_ct_and_idle_battery"
            elif near("grid",CT_BAND_KW):
                state="near_zero_ct_with_battery_flow"
            else:state="other_or_mixed_flow"
            stamp=int(hour.replace(tzinfo=timezone.utc).timestamp())
            if stamp in out:raise ValueError("Duplicate site hour")
            out[stamp]={"state":state,"site_signature":r["source_signature"],
                        "site_pv_kwh":energy("pv","positive_kwh"),"office_kwh":energy("load","positive_kwh"),
                        "battery_charge_kwh":energy("battery","negative_kwh"),
                        "battery_discharge_kwh":energy("battery","positive_kwh"),
                        "grid_import_kwh":energy("grid","positive_kwh"),
                        "grid_export_kwh":energy("grid","negative_kwh"),
                        "generator_import_kwh":energy("generator","positive_kwh"),
                        "generator_export_kwh":energy("generator","negative_kwh")}
    return out

def describe(starts,actual,modeled,context,kwp):
    """Residuals grouped by observed flow; no classification of confirmed loss."""
    counts={};groups={};full_context_starts=[]
    for s in starts:
        p=math.fsum(modeled[s].values())
        if p<.05*kwp:continue
        a=math.fsum(actual[s]["values"].values())
        row=context.get(s)
        state=row["state"] if row else "missing_full_site_context"
        if row:full_context_starts.append(s)
        key=(state,row["site_signature"] if row else None)
        g=groups.setdefault(key,{"state":state,"site_signature":key[1],"hours":0,"actual_mppt_kwh":0.0,"modeled_potential_kwh":0.0,
                                  "site_pv_kwh":0.0,"office_kwh":0.0,"battery_charge_kwh":0.0,"battery_discharge_kwh":0.0,
                                  "grid_import_kwh":0.0,"grid_export_kwh":0.0,"generator_import_kwh":0.0,"generator_export_kwh":0.0})
        g["hours"]+=1;g["actual_mppt_kwh"]+=a;g["modeled_potential_kwh"]+=p
        for k in ("site_pv_kwh","office_kwh","battery_charge_kwh","battery_discharge_kwh","grid_import_kwh","grid_export_kwh","generator_import_kwh","generator_export_kwh"):
            if row:g[k]+=row[k]
            else:g[k]=None
        counts[state]=counts.get(state,0)+1
    for g in groups.values():g["model_minus_actual_kwh"]=g["modeled_potential_kwh"]-g["actual_mppt_kwh"]
    return {"daylight_hours":sum(counts.values()),"counts":counts,"groups":list(groups.values()),
            "full_context_hour_starts_utc":full_context_starts,
            "scope":"master_external_ct_full_utc5_intervals","curtailment_verified":False,
            "historical_soc_verified":False,"historical_bms_limits_verified":False,
            "historical_grid_voltage_verified":False,"historical_zero_export_mode_verified":False,
            "physical_calibration_eligible_hours":0,
            "thresholds_kw":{"ct_near_zero":float(CT_BAND_KW),"battery_idle":float(BAT_IDLE_KW),"generator_idle":float(GEN_IDLE_KW)}}

def read_context(query,devices,first,end,cutoff):
    from .energy_integral_audit import select_bindings
    from .site_history import source_signature
    from .site_rollup_store import read_records
    sig=source_signature(devices,select_bindings(query,devices,common_only=True,site_balance=True))
    rows,dirty=read_records(query,first,end,cutoff,sig,include_history=True)
    return hourly_context(rows),{"state":"available" if rows else "no_compatible_site_rows","days":len(rows),"replay_dirty_days":dirty}
