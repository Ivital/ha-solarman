"""Read-only bounded battery planning on explicit AC/DC energy boundaries.

An advisory scenario, not a schedule, BMS limit, SOH, or outage guarantee.
The precharge budget is a user assumption before the horizon, not a TOU command.
"""
from datetime import timedelta
from math import isfinite

METHOD="site-plan-v1"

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
    for load,pv in reversed(converted):
        deficit=load-pv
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
    unserved=spill=0.
    first_shortfall=None
    first_reserve_breach=None
    for h,(load,pv),need in zip(hours,converted,reversed(envelopes)):
        begin=energy
        net=pv-load
        charge=discharge=shortfall=excess=0.
        if net>=0:
            charge=min(net*ec,charge_limit,max(0.,cap-energy))
            energy+=charge
            excess=max(0.,net-charge/ec)
        else:
            discharge=min(-net/ed,discharge_limit,max(0.,energy-reserve))
            energy-=discharge
            shortfall=max(0.,-net-discharge*ed)
        if shortfall>1e-8 and first_shortfall is None:first_shortfall=h["start"]
        if min(begin,energy)<reserve-1e-8 and first_reserve_breach is None:first_reserve_breach=h["start"]
        unserved+=shortfall;spill+=excess
        rows.append({**h,"scenario_load_kwh":load,"pv_ac_equivalent_kwh":pv,
                     "required_start_soc":100*need/cap,"start_soc":100*begin/cap,
                     "end_soc":100*energy/cap,"stored_charge_kwh":charge,
                     "stored_discharge_kwh":discharge,"grid_support_kwh":shortfall,"excess_pv_kwh":excess})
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
                       "grid_support_kwh":unserved,"excess_pv_kwh":spill,"end_soc":100*energy/cap,
                       "horizon_hours":len(hours)}}
