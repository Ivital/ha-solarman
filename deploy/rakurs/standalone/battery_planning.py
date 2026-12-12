"""Read-only bounded battery planning on explicit AC/DC energy boundaries.

An advisory scenario, not a schedule, BMS limit, SOH, or outage guarantee.
The precharge budget is a user assumption before the horizon, not a TOU command.
"""
from datetime import timedelta
from math import isfinite
import re

METHOD="site-plan-v1"

def parse_hour_values(raw,horizon,maximum):
    """Explicit zero is valid. Unspecified hour remains absent."""
    if not isinstance(raw,str) or len(raw)>2048:raise ValueError("Hourly input size")
    result={}
    if not raw.strip():return result
    for item in raw.split(","):
        match=re.fullmatch(r"\s*(\d{1,2})\s*:\s*(\d{1,3}(?:\.\d{1,4})?)\s*",item)
        if not match:raise ValueError("Expected hour:value")
        index,value=int(match[1]),float(match[2])
        if index in result or not 0<=index<horizon or not 0<=value<=maximum:
            raise ValueError("Invalid or duplicate hour")
        result[index]=value
    return result


def parse_grid_windows(raw,horizon):
    """Half-open scenario intervals indexed by elapsed horizon hour.
    AC supply limit includes both direct load and battery charging.
    No inferred availability, no overlap, no implicit power.
    """
    if not isinstance(raw,str) or len(raw)>2048:raise ValueError("Grid input size")
    result=[]
    if not raw.strip():return result
    for item in raw.split(","):
        match=re.fullmatch(r"\s*(\d{1,2})\s*-\s*(\d{1,2})\s*:\s*(\d{1,2}(?:\.\d{1,4})?)\s*",item)
        if not match:raise ValueError("Expected start-end:kw")
        lo,hi,kw=int(match[1]),int(match[2]),float(match[3])
        if not 0<=lo<hi<=horizon or not 0<kw<=40:raise ValueError("Grid window bounds")
        result.append({"start_hour":lo,"end_hour":hi,"ac_limit_kw":kw})
    result.sort(key=lambda w:w["start_hour"])
    if any(a["end_hour"]>b["start_hour"] for a,b in zip(result,result[1:])):
        raise ValueError("Overlapping grid windows")
    return result


def plan(hours,params):
    p=dict(params)
    ranges={"capacity_kwh":(.01,10000),"initial_soc":(0,100),"reserve_soc":(0,100),
            "charge_efficiency":(.5,1),"discharge_efficiency":(.5,1),
            "pv_dc_to_ac_efficiency":(.5,1),"grid_charge_kw":(0,40),
            "battery_charge_limit_kw":(0,40),"battery_discharge_limit_kw":(0,40),
            "charge_hours":(0,24),"load_factor":(1,3)}
    for key,(low,high) in ranges.items():
        v=float(p[key])
        if not isfinite(v) or not low<=v<=high:raise ValueError(key)
        p[key]=v
    if p["pv_input_scope"] not in ("dc_pv_potential","manual_ac_equivalent","zero"):
        raise ValueError("PV input scope")
    if not 1<=len(hours)<=48:raise ValueError("Horizon must contain 1..48 hours")
    grid_caps=[0.]*len(hours)
    for w in p.get("grid_windows",[]):
        lo,hi,kw=w["start_hour"],w["end_hour"],float(w["ac_limit_kw"])
        if type(lo) is not int or type(hi) is not int or not 0<=lo<hi<=len(hours) or not isfinite(kw) or not 0<kw<=40 or any(grid_caps[lo:hi]):
            raise ValueError("Invalid or overlapping grid window")
        grid_caps[lo:hi]=[kw]*(hi-lo)
    for i,h in enumerate(hours):
        if h["end"]-h["start"]!=timedelta(hours=1) or (i and hours[i-1]["end"]!=h["start"]):
            raise ValueError("Noncontiguous hourly horizon")
        for k in ("load_kwh","pv_kwh"):
            if h[k] is not None and (not isfinite(float(h[k])) or float(h[k])<0):
                raise ValueError("Invalid energy input")
    base={"method":METHOD,"parameters":p,"physical_limits_verified":False,
          "physical_capacity_verified":False,"physical_efficiency_verified":False,
          "aggregation_verified":False,"control_commands":False,
          "initial_soc_reference":"before_assumed_precharge","precharge_availability_verified":False,
          "scenario_only":True,"resolution_seconds":3600}
    if any(h[k] is None for h in hours for k in ("load_kwh","pv_kwh")):
        return {**base,"state":"insufficient_data","hours":hours,"summary":None}
    cap=p["capacity_kwh"];reserve=cap*p["reserve_soc"]/100
    initial=cap*p["initial_soc"]/100
    ec=p["charge_efficiency"];ed=p["discharge_efficiency"]
    pv_factor=p["pv_dc_to_ac_efficiency"] if p["pv_input_scope"]=="dc_pv_potential" else 1.
    charge_limit=p["battery_charge_limit_kw"]
    discharge_limit=p["battery_discharge_limit_kw"]
    converted=[]
    for h in hours:
        load=float(h["load_kwh"])*p["load_factor"]
        pv=float(h["pv_kwh"])*pv_factor
        converted.append((load,pv))
    # Backward stored-energy envelope, respecting charge cap. Demand above
    # the assumed discharge cap cannot be solved by more capacity alone.
    required=reserve
    maximum=reserve
    envelopes=[]
    power_feasible=True
    for (load,pv),grid_cap in reversed(list(zip(converted,grid_caps))):
        deficit=load-pv-grid_cap
        if deficit>=0:
            demand=deficit/ed
            power_feasible=power_feasible and demand<=discharge_limit+1e-9
            required+=demand
        else:
            required=max(reserve,required-min(-deficit*ec,charge_limit))
        maximum=max(maximum,required)
        envelopes.append(required)
    target=min(cap,max(initial,required))
    grid_required=max(0.,target-initial)/ec
    effective_grid_kw=min(p["grid_charge_kw"],charge_limit/ec)
    budget=effective_grid_kw*p["charge_hours"]
    grid_charge=min(grid_required,budget)
    energy=min(cap,initial+grid_charge*ec)
    start=energy
    rows=[]
    unserved=spill=grid_total=grid_charge_horizon=0.
    first_shortfall=None
    first_reserve_breach=None
    for h,(load,pv),need,grid_cap in zip(hours,converted,reversed(envelopes),grid_caps):
        begin=energy
        # PV serves AC load first, then explicitly available grid capacity.
        # Remaining PV/AC grid capacity may charge within one shared DC cap.
        net=pv-load
        grid_direct=min(grid_cap,max(0.,-net))
        net+=grid_direct
        charge=discharge=shortfall=excess=grid_charge_now=0.
        if net>=0:
            pv_charge=min(net*ec,charge_limit,max(0.,cap-energy))
            energy+=pv_charge
            excess=max(0.,net-pv_charge/ec)
            grid_stored=min((grid_cap-grid_direct)*ec,max(0.,charge_limit-pv_charge),max(0.,cap-energy))
            energy+=grid_stored
            grid_charge_now=grid_stored/ec
            charge=pv_charge+grid_stored
        else:
            discharge=min(-net/ed,discharge_limit,max(0.,energy-reserve))
            energy-=discharge
            shortfall=max(0.,-net-discharge*ed)
        grid_total+=grid_direct+grid_charge_now
        grid_charge_horizon+=grid_charge_now
        if shortfall>1e-8 and first_shortfall is None:first_shortfall=h["start"]
        if min(begin,energy)<reserve-1e-8 and first_reserve_breach is None:first_reserve_breach=h["start"]
        unserved+=shortfall;spill+=excess
        rows.append({**h,"scenario_load_kwh":load,"pv_ac_equivalent_kwh":pv,
                     "required_start_soc":100*need/cap,"start_soc":100*begin/cap,
                     "end_soc":100*energy/cap,"stored_charge_kwh":charge,
                     "stored_discharge_kwh":discharge,"grid_support_kwh":shortfall,"excess_pv_kwh":excess,
                     "grid_available_ac_kw":grid_cap,"grid_direct_load_kwh":grid_direct,
                     "grid_charge_ac_kwh":grid_charge_now,"grid_import_kwh":grid_direct+grid_charge_now})
    capacity_feasible=maximum<=cap+1e-9
    window_feasible=grid_required<=budget+1e-9
    feasible=capacity_feasible and window_feasible and power_feasible and first_reserve_breach is None and unserved<=1e-8
    return {**base,"state":"feasible_scenario" if feasible else "grid_support_required","hours":rows,
            "summary":{"minimum_start_soc":100*required/cap,"maximum_required_soc":100*maximum/cap,
                       "target_soc":100*target/cap,"achievable_start_soc":100*start/cap,
                       "grid_charge_required_kwh":grid_required,"grid_charge_possible_kwh":grid_charge,
                       "grid_charge_budget_kwh":budget,"effective_grid_charge_kw":effective_grid_kw,
                       "capacity_feasible":capacity_feasible,"window_feasible":window_feasible,
                       "power_feasible":power_feasible,"first_grid_support_at":first_shortfall,
                       "first_reserve_breach_at":first_reserve_breach,
                       "load_kwh":sum(x[0] for x in converted),
                       "pv_ac_equivalent_kwh":sum(x[1] for x in converted),
                       "grid_support_kwh":unserved,"unserved_load_kwh":unserved,
                       "horizon_grid_import_kwh":grid_total,"horizon_grid_charge_kwh":grid_charge_horizon,
                       "grid_window_hours":sum(v>0 for v in grid_caps),
                       "excess_pv_kwh":spill,"end_soc":100*energy/cap,
                       "horizon_hours":len(hours)}}
