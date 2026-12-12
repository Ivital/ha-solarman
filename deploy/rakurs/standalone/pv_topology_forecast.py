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
PLANNING_LOOKAHEAD_HOURS=96
PROVIDER_FORECAST_HOURS=104
MAX_PROVIDER_HOURS=112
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
                                 "estimated_kwh":None if specific is None else specific*t["kwp"],
                                 "specific_kwh_kwp":specific})
        def total(values):
            return sum(values) if values and all(v is not None for v in values) else None
        inv=[{"slot":s,"estimated_kwh":total([t["estimated_kwh"] for t in track_values if t["slot"]==s])} for s in (1,2)]
        system=total([a["estimated_kwh"] for a in inv])
        hours.append({"start_utc":iso(stamp),"end_utc":iso(stamp+3600),"state":"available" if system is not None else "unavailable",
                      "reason":reason,"planes":list(plane_values.values()),"trackers":track_values,"inverters":inv,
                      "estimated_kwh":system})
    valid=[h["estimated_kwh"] for h in hours if h["estimated_kwh"] is not None]
    tracker_summary=[]
    for t in trackers:
        vals=[x["estimated_kwh"] for h in hours for x in h["trackers"]
              if (x["slot"],x["mppt"])==(t["slot"],t["mppt"]) and x["estimated_kwh"] is not None]
        energy=sum(vals) if vals else None
        tracker_summary.append({"slot":t["slot"],"mppt":t["mppt"],"plane":t["plane"],"kwp":t["kwp"],
            "coverage_hours":len(vals),"expected_hours":len(hours),"estimated_kwh":energy,
            "specific_kwh_kwp":energy/t["kwp"] if energy is not None else None})
    return {"state":"available" if valid else "unavailable","method":MODEL,"estimated":True,
            "orientation_state":summary["orientation_state"],"power_scope":"dc_pv_potential",
            "thermal_model":"NOCT","gamma_per_c":params["gamma_per_c"],"residual_pr_assumed":True,
            "ac_clipping_modeled":False,"shading_modeled":False,"curtailment_modeled":False,
            "total_kwp":summary["total_kwp"],"expected_hours":len(hours),"common_hours":len(valid),
            "complete":len(valid)==len(hours),"estimated_kwh":sum(valid) if valid else None,
            "tracker_summary":tracker_summary,"hours":hours}


# Provider radiation averages refer to the hour END. Temperatures are
# instantaneous; average the two adjacent endpoint values as an approximation.
PROVIDER_FIELDS={"shortwave_radiation":"ghi_wh_m2","direct_radiation":"bhi_wh_m2",
                 "diffuse_radiation":"dhi_wh_m2","direct_normal_irradiance":"bni_wh_m2"}
PROVIDER_UNITS={**{k:"W/m²" for k in PROVIDER_FIELDS},"temperature_2m":"°C"}

def provider_payload(payload):
    h=payload["hourly"];u=payload["hourly_units"]
    stamps=h["time"]
    if (not isinstance(stamps,list) or not 1<=len(stamps)<=MAX_PROVIDER_HOURS or
        any(type(t) is not int or t%3600 for t in stamps) or
        any(a>=b for a,b in zip(stamps,stamps[1:]))):
        raise ValueError("Invalid provider time axis")
    for k,unit in PROVIDER_UNITS.items():
        if u.get(k)!=unit or not isinstance(h[k],list) or len(h[k])!=len(stamps):
            raise ValueError("Invalid provider units or column length")
    return {"hourly":{"time":stamps,**{k:h[k] for k in PROVIDER_UNITS}},
            "hourly_units":dict(PROVIDER_UNITS)}

def provider_model(payload,config,now,*,planning=False):
    p=provider_payload(payload)["hourly"]
    lo=(int(now)//3600+1)*3600;hi=lo+48*3600
    if planning:
        # Keep the public forecast and causal accuracy archive at 48 hours.
        # Planner may start tomorrow and run another 48 hours. Clip to actual
        # provider endpoints; the last timestamp is the END of its last hour.
        hi=min(lo+PLANNING_LOOKAHEAD_HOURS*3600,p["time"][-1])
        lo=max(lo,p["time"][0])
        if hi<=lo:
            return {"state":"unavailable","arrays":[],"model_basis":"physical_topology",
                    "power_scope":"dc_pv_potential","planning_lookahead_hours":PLANNING_LOOKAHEAD_HOURS}
    temp=dict(zip(p["time"],p["temperature_2m"]))
    rows=[]
    for i,end in enumerate(p["time"]):
        start=end-3600
        if not lo<=start<hi:continue
        a=finite(temp.get(start),-90,65);b=finite(temp.get(end),-90,65)
        rows.append({"stamp":start,**{name:p[key][i] for key,name in PROVIDER_FIELDS.items()},
                     "temperature_c":(a+b)/2 if a is not None and b is not None else None})
    report=model(config["topology"],config["profile"],config["latitude"],config["longitude"],rows,lo,hi)
    arrays=[]
    for inv in config["arrays"]:
        s=inv["slot"];kwp=inv["kwp"];hours=[]
        for h in report["hours"]:
            v=next(a["estimated_kwh"] for a in h["inverters"] if a["slot"]==s)
            planes={a["plane"]:a["poa_wh_m2"] for a in h["planes"]}
            members=[t for t in h["trackers"] if t["slot"]==s]
            poa=sum(planes[t["plane"]]*t["kwp"] for t in members)/kwp if v is not None else None
            hours.append({"start_utc":h["start_utc"],"end_utc":h["end_utc"],"kw":v,
                          "gti_w_m2":poa,"specific_kwh_kwp":v/kwp if v is not None else None})
        valid=[h["kw"] for h in hours if h["kw"] is not None]
        arrays.append({"slot":s,"kwp":kwp,"tilt":None,"azimuth":None,"ac_limit_kw":None,
                       "performance_ratio":None,"basis":"physical_inverter",
                       "coverage_hours":len(valid),"hours":hours,
                       "estimated_kwh":sum(valid) if valid else None,
                       "specific_kwh_kwp":sum(valid)/kwp if valid else None})
    return {**report,"provider":"Open-Meteo","arrays":arrays,"model_basis":"physical_topology",
            "temperature_source":"mean_of_adjacent_instantaneous_endpoints",
            "time_axis":"preceding_hour_radiation","provider_requests_per_refresh":1,
            **({"planning_lookahead_hours":PLANNING_LOOKAHEAD_HOURS} if planning else {})}

def retrieve(config,_unused=None):
    from . import solar_forecast as weather
    host="customer-api.open-meteo.com" if config["provider"]=="open_meteo_customer" else "api.open-meteo.com"
    args={"latitude":config["latitude"],"longitude":config["longitude"],
          "hourly":",".join(PROVIDER_UNITS),"temperature_unit":"celsius","timeformat":"unixtime",
          "timezone":"UTC","forecast_hours":PROVIDER_FORECAST_HOURS}
    if config["api_key"]:args["apikey"]=config["api_key"]
    req=weather.Request("https://"+host+"/v1/forecast?"+weather.urlencode(args),
                        headers={"User-Agent":"RAKURS forecast/1"})
    with weather.build_opener(weather.NoRedirect(),weather.ProxyHandler({})).open(req,timeout=4) as response:
        raw=response.read(100001)
    if len(raw)>100000:raise ValueError("Forecast payload too large")
    import json
    return provider_payload(json.loads(raw))


def historical_model(topology,profile,site,lo,hi,*,cams_path=None,nasa_path=None):
    """One completed Kyiv day (<=25 UTC hours), immutable local archives only.

    CAMS integrated hourly irradiance and NASA POWER hourly temperature are
    inputs to exactly the same physical model as the forecast. Historical
    resource estimates are not reconstructed forecasts or actual MPPT energy.
    """
    import sqlite3
    from contextlib import closing
    from . import weather_history as nasa
    if type(lo) is not int or type(hi) is not int or lo%3600 or hi%3600 or not 0<hi-lo<=25*3600:
        raise ValueError("Historical model requires a bounded hourly window")
    source={"radiation_source":"CAMS Radiation Service v4.6",
            "temperature_source":"NASA POWER","resource_basis":"historical_resource_estimate",
            "actual_mppt_energy_verified":False,"physical_boundary_verified":False}
    try:
        with closing(nasa.connect_read(cams_path or sr.DB)) as con:
            nasa.verify_site(con,site)
            meta=dict(con.execute("SELECT key,value FROM metadata"))
            if meta.get("source")!="CAMS Radiation Service v4.6":
                raise ValueError("Unexpected CAMS source")
            con.row_factory=sqlite3.Row
            records=[dict(r) for r in con.execute(
                "SELECT stamp,ghi_wh_m2,bhi_wh_m2,dhi_wh_m2,bni_wh_m2 FROM solar "
                "WHERE stamp>=? AND stamp<? AND reliability>0 ORDER BY stamp",(lo,hi))]
        with closing(nasa.connect_read(nasa_path or nasa.DB)) as con:
            nasa.verify_site(con,site)
            temps=dict(con.execute("SELECT stamp,temperature_c FROM weather WHERE stamp>=? AND stamp<?",(lo,hi)))
    except FileNotFoundError:
        return {**source,"state":"unavailable","reason":"resource_archive_missing","hours":[],"tracker_summary":[]}
    for row in records:
        row["temperature_c"]=temps.get(row["stamp"])
    return {**source,**model(topology,profile,site["latitude"],site["longitude"],records,lo,hi)}
