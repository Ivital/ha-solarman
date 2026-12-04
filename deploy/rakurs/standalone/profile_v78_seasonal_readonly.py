#!/usr/bin/env python3
"""Read-only V78 seasonal scenario: train on complete 2025, validate on
complete overlapping 2026 months. PV2 is fixed; no physical recommendation.
Run as rakurs against the installed V77 model. No network, MySQL or Modbus.
"""
from datetime import date
import json
import math


def emit(key,value):
    print(key+"="+json.dumps(value,ensure_ascii=False,allow_nan=False,sort_keys=True),flush=True)


PV2_FIXED_TILT=95


def monthly_grid(report,slot):
    out={}
    for month in report["monthly"]:
        if month["hours"]!=month["expected_hours"]:
            continue
        array=next(a for a in month["arrays"] if a["slot"]==slot)
        values=array["candidates"]
        grid={a["tilt"]:a["specific_kwh_kwp"] for a in values}
        if set(grid)!=set(range(0,91,5)) or any(v is None or not math.isfinite(v) or v<0 for v in grid.values()):
            raise ValueError("Invalid complete monthly grid")
        if slot==2:
            fixed=array["baseline"]
            value=fixed["specific_kwh_kwp"]
            if fixed["tilt"]!=PV2_FIXED_TILT or value is None or not math.isfinite(value) or value<0:
                raise ValueError("Invalid fixed PV2 baseline")
            grid[PV2_FIXED_TILT]=value
        out[month["month"]]=grid
    return out


def evaluate(plan,months,pv1,pv2):
    if not months:
        raise ValueError("No complete validation months")
    ref1=sum(pv1[m][60] for m in months)*19.6
    ref2=sum(pv2[m][PV2_FIXED_TILT] for m in months)*5.6
    candidate=sum(pv1[m][plan[m-1]] for m in months)*19.6
    gain=candidate-ref1
    return {"months":months,"pv1_baseline_kwh":round(ref1,3),"pv1_scenario_kwh":round(candidate,3),
            "pv2_fixed_kwh":round(ref2,3),"total_kwh":round(candidate+ref2,3),
            "gain_kwh":round(gain,3),"pv1_gain_pct":round(100*gain/ref1,4) if ref1 else None,
            "system_gain_pct":round(100*gain/(ref1+ref2),4) if ref1+ref2 else None}


def main():
    from standalone import solar_resource as solar, weather_history as nasa, solar_forecast as weather, pv_profile
    profile=pv_profile.load()
    if profile is None or [(a["slot"],a["tilt"],a["azimuth"]) for a in profile["arrays"]]!=[(1,60,220),(2,PV2_FIXED_TILT,130)]:
        raise SystemExit("STOP: unexpected PV geometry")
    site=weather.load_config()
    if site is None:raise SystemExit("STOP: site missing")
    for name,path in (("CAMS",solar.DB),("NASA",nasa.DB)):
        con=nasa.connect_read(path)
        try:nasa.verify_site(con,site)
        finally:con.close()
        print(name+"_SITE=PASS",flush=True)
    params=solar.optimization_parameters({**pv_profile.parameters(profile),"kwp1":19.6,"kwp2":5.6,
                                          "ac1":None,"ac2":None,"thermal":"1"})
    emit("SCENARIO",{"parameters":params,"capacity_verified":False,"shading_model":False,
                     "physical_mapping_verified":False,"mechanical_adjustability_verified":False,
                     "pv2_fixed_tilt":PV2_FIXED_TILT,"selection_year":2025,"validation_year":2026})
    reports={}
    grids={}
    for year in (2025,2026):
        report=solar.optimization_report(date(year,1,1),"year",params)
        if report["state"]!="available":raise SystemExit("STOP: year not available")
        reports[year]=report
        grids[year]={slot:monthly_grid(report,slot) for slot in (1,2)}
        emit("COVERAGE",{"year":year,"hours":report["hours"],"expected_hours":report["expected_hours"],
                         "complete_months":sorted(grids[year][1].keys() & grids[year][2].keys()),
                         "monthly":[{"month":m["month"],"hours":m["hours"],"expected_hours":m["expected_hours"]} for m in report["monthly"]]})
    all_months=list(range(1,13))
    if not reports[2025]["complete"] or any(sorted(grids[2025][s])!=all_months for s in (1,2)):
        raise SystemExit("STOP: training year incomplete")
    validation=sorted(grids[2026][1].keys() & grids[2026][2].keys())
    if not validation:raise SystemExit("STOP: no complete validation months")
    p1=grids[2025][1];p2=grids[2025][2]
    for month in all_months:
        best=max(p1[month].values())
        angles=[t for t,v in p1[month].items() if math.isclose(v,best,rel_tol=1e-10,abs_tol=1e-8)]
        emit("PV1_MONTH",{"month":month,"best_tilts":angles,"baseline_kwh":round(p1[month][60]*19.6,3),
                          "best_kwh":round(best*19.6,3),"pv2_fixed_kwh":round(p2[month][PV2_FIXED_TILT]*5.6,3)})
    for limit in (0,2,4,12):
        plan=solar.cyclic_tilt_schedule([p1[m] for m in all_months],limit)
        emit("PLAN",{"max_changes":limit,"actual_changes":plan["changes"],"tilts":plan["tilts"],
                     "change_months":plan["change_months"],"training_2025":evaluate(plan["tilts"],all_months,p1,p2),
                     "matched_2025":evaluate(plan["tilts"],validation,p1,p2),
                     "validation_2026":evaluate(plan["tilts"],validation,grids[2026][1],grids[2026][2])})
    print("PROVIDER_REQUESTS=0 MYSQL_WRITES=0 MODBUS_COMMANDS=0")
    print("RAKURS_V78_SEASONAL_AUDIT=PASS")


if __name__=="__main__":
    main()
