"""Topology-aware hourly PV potential; no provider calls or configuration writes.

Inputs are preceding-hour irradiance converted to Wh/m² for an explicitly
identified UTC interval, plus mean ambient temperature. Output is estimated DC
PV yield, not AC output or a guarantee of available/accepted generation.
"""
import math
from datetime import datetime, timezone
from . import pv_profile
from . import solar_resource as sr

MAX_HOURS=744
MODEL="topology_hourly_poa_noct_v1"

def finite(value,lo,hi):
    if isinstance(value,bool) or not isinstance(value,(int,float)):
        return None
    return float(value) if math.isfinite(value) and lo<=value<=hi else None

def iso(stamp):
    return datetime.fromtimestamp(stamp,timezone.utc).isoformat().replace("+00:00","Z")

def model(topology,profile,latitude,longitude,rows,lo,hi):
    """Half-open UTC interval; absent/invalid input remains null, never zero.

    The legacy profile provides residual PR, albedo and NOCT assumptions only.
    Its capacities, geometry and gamma never override the installed inventory.
    """
    if type(lo) is not int or type(hi) is not int or lo%3600 or hi%3600 or not 0<hi-lo<=MAX_HOURS*3600:
        raise ValueError("Invalid hourly window")
    if finite(latitude,-90,90) is None or finite(longitude,-180,180) is None:
        raise ValueError("Invalid site")
    summary=pv_profile.topology_summary(topology)
    profile=pv_profile.validate(profile)
    planes={p["plane"]:p for p in summary["planes"]}
    trackers=[t for t in summary["trackers"] if t["strings"]]
    pr={a["slot"]:a["performance_ratio"] for a in profile["arrays"]}
    params={"thermal":True,"noct_c":profile["noct_c"],
            "gamma_per_c":summary["module"]["gamma_per_c"]}
    geom={i:sr.prepared_geometry(p["tilt"],p["azimuth"]) for i,p in planes.items()}
    indexed={}
    for row in rows:
        stamp=row.get("stamp")
        if type(stamp) is not int or stamp%3600 or not lo<=stamp<hi or stamp in indexed:
            raise ValueError("Invalid or duplicate resource hour")
        indexed[stamp]=row
        if len(indexed)>MAX_HOURS:raise ValueError("Too many resource hours")
    hours=[]
    for stamp in range(lo,hi,3600):
        row=indexed.get(stamp,{})
        rad={k:finite(row.get(k),0,2000) for k in
             ("ghi_wh_m2","bhi_wh_m2","dhi_wh_m2","bni_wh_m2")}
        temp=finite(row.get("temperature_c"),-90,65)
        reason=None
        if any(v is None for v in rad.values()):reason="missing_or_invalid_irradiance"
        elif temp is None:reason="missing_or_invalid_temperature"
        elif abs(rad["ghi_wh_m2"]-rad["bhi_wh_m2"]-rad["dhi_wh_m2"])>max(10.,.05*rad["ghi_wh_m2"]):
            reason="inconsistent_horizontal_components"
        else:
            daylight=[v for off in range(150,3600,300) if (v:=sr.sun_vector(stamp+off,latitude,longitude))[2]>0]
            if rad["bni_wh_m2"]>0 and not daylight:reason="direct_radiation_without_geometric_daylight"
        plane_values={}
        for i in planes:
            poa=None if reason else sr.prepared_poa(rad,daylight,geom[i],profile["albedo"])
            specific=None if poa is None else sr.optimization_yield(poa,{"pr":pr[i],"ac_kw":None},params,temp)
            plane_values[i]={"plane":i,"poa_wh_m2":poa,"specific_kwh_kwp":specific,
                             "estimated_kwh":None if specific is None else specific*planes[i]["kwp"]}
        track_values=[]
        for t in trackers:
            specific=plane_values[t["plane"]]["specific_kwh_kwp"]
            track_values.append({"slot":t["slot"],"mppt":t["mppt"],"plane":t["plane"],"kwp":t["kwp"],
                                 "estimated_kwh":None if specific is None else specific*t["kwp"]})
        def total(values):
            return sum(values) if values and all(v is not None for v in values) else None
        inv=[{"slot":s,"estimated_kwh":total([t["estimated_kwh"] for t in track_values if t["slot"]==s])} for s in (1,2)]
        system=total([a["estimated_kwh"] for a in inv])
        hours.append({"start_utc":iso(stamp),"end_utc":iso(stamp+3600),"state":"available" if system is not None else "unavailable",
                      "reason":reason,"planes":list(plane_values.values()),"trackers":track_values,"inverters":inv,
                      "estimated_kwh":system})
    valid=[h["estimated_kwh"] for h in hours if h["estimated_kwh"] is not None]
    return {"state":"available" if valid else "unavailable","method":MODEL,"estimated":True,
            "orientation_state":summary["orientation_state"],"power_scope":"dc_pv_potential",
            "thermal_model":"NOCT","gamma_per_c":params["gamma_per_c"],"residual_pr_assumed":True,
            "ac_clipping_modeled":False,"shading_modeled":False,"curtailment_modeled":False,
            "total_kwp":summary["total_kwp"],"expected_hours":len(hours),"common_hours":len(valid),
            "complete":len(valid)==len(hours),"estimated_kwh":sum(valid) if valid else None,"hours":hours}
