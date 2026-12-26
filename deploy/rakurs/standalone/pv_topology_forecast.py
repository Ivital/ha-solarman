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
        # An inverter whose trackers are all documented as not installed produces exactly zero. Missing
        # weather for an inverter that does have active trackers still stays null, never zero.
        inv=[{"slot":s,"estimated_kwh":0.0 if not any(t["slot"]==s for t in track_values)
              else total([t["estimated_kwh"] for t in track_values if t["slot"]==s])} for s in (1,2)]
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
    return {**report,"provider":"NOAA GFS" if config.get("provider")==NOAA_PROVIDER else "Open-Meteo","arrays":arrays,"model_basis":"physical_topology",
            "temperature_source":"mean_of_adjacent_instantaneous_endpoints",
            "time_axis":"preceding_hour_radiation","provider_requests_per_refresh":None if config.get("provider")==NOAA_PROVIDER else 1,
            **({"direct_normal_basis":"estimated_from_horizontal_beam_and_solar_geometry"} if config.get("provider")==NOAA_PROVIDER else {}),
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


# NOAA/NCEP GFS Gaussian surface flux. Extract the site locally; requests
# contain a fixed broad region rather than installation coordinates.
NOAA_FIELDS={192:"ghi",200:"vb",201:"vd",202:"nb",203:"nd"}
NOAA_REGION={"leftlon":"30","rightlon":"36","toplat":"50","bottomlat":"46"}
NOAA_PROVIDER="noaa_gfs"
NOAA_MAX_LEAD=120

def noaa_cycle(now):
    return (int(now)-7*3600)//21600*21600

def noaa_hour_energy(previous,current,lead):
    """Convert the actual GRIB averaging interval to one-hour Wh/m2."""
    start,end,value=current
    if end!=lead or not 0<=start<end or finite(value,0,2000) is None:
        return None
    if end-start==1:return value
    if previous is None:return None
    a,b,v=previous
    if a!=start or b!=end-1 or finite(v,0,2000) is None:return None
    delta=(end-start)*value-(b-a)*v
    # Packed flux rounding can create tiny negative differences.
    if -.25<=delta<0:return 0.
    return finite(delta,0,2000)

def noaa_components(previous,current,lead,stamp,latitude,longitude):
    values={k:noaa_hour_energy(previous.get(k),current[k],lead) if k in current else None
            for k in NOAA_FIELDS.values()}
    if any(v is None for v in values.values()):return (None,)*4
    ghi=values["ghi"];bhi=values["vb"]+values["nb"];dhi=values["vd"]+values["nd"]
    if abs(ghi-bhi-dhi)>max(10.,.05*ghi):return (None,)*4
    # Approximate integrated DNI with constant direct-normal flux during
    # sun-up samples; identical projection geometry to the physical kernel.
    daylight=[v[2] for off in range(150,3600,300) if (v:=sr.sun_vector(stamp+off,latitude,longitude))[2]>0]
    dni=0. if bhi==0 else bhi/(sum(daylight)/len(daylight)) if daylight else None
    if finite(dni,0,2000) is None:return (None,)*4
    return ghi,bhi,dhi,dni

def noaa_decode(data,cycle,lead,latitude,longitude):
    import eccodes as ec
    from tempfile import TemporaryFile
    if len(data)>8_000_000 or not data.startswith(b"GRIB"):raise ValueError("Invalid regional GRIB")
    pos=0
    while pos<len(data):
        if data[pos:pos+4]!=b"GRIB" or data[pos+7:pos+8]!=b"\x02" or len(data)-pos<16:
            raise ValueError("Invalid GRIB2 header")
        n=int.from_bytes(data[pos+8:pos+16],"big")
        if n<20 or pos+n>len(data) or data[pos+n-4:pos+n]!=b"7777":raise ValueError("Invalid GRIB2 framing")
        pos+=n
    issue=datetime.fromtimestamp(cycle,timezone.utc)
    valid=datetime.fromtimestamp(cycle+lead*3600,timezone.utc)
    expected=(int(issue.strftime("%Y%m%d")),int(issue.strftime("%H%M")),int(valid.strftime("%Y%m%d")),int(valid.strftime("%H%M")))
    fields={};grid=None
    with TemporaryFile() as stream:
        stream.write(data);stream.seek(0)
        while (g:=ec.codes_grib_new_from_file(stream)) is not None:
            try:
                get=lambda k:ec.codes_get(g,k)
                code=(get("discipline"),get("parameterCategory"),get("parameterNumber"))
                level=get("typeOfLevel");kind=get("stepType")
                if code==(0,0,0) and level=="heightAboveGround" and get("level")==2 and kind=="instant":
                    key="temp";unit="K"
                elif code[:2]==(0,4) and code[2] in NOAA_FIELDS and level=="surface" and kind=="avg":
                    key=NOAA_FIELDS[code[2]];unit="W m**-2"
                else:continue
                if key in fields or get("units")!=unit or get("gridType")!="regular_gg" or tuple(get(k) for k in ("dataDate","dataTime","validityDate","validityTime"))!=expected:
                    raise ValueError("Unexpected GRIB field")
                a,b=get("startStep"),get("endStep")
                if get("stepUnits")!=1 or b!=lead or (key=="temp" and a!=b) or (key!="temp" and not 0<=a<b):
                    raise ValueError("Unexpected GRIB step")
                nearest=ec.codes_grib_find_nearest(g,latitude,longitude)[0]
                point=(float(nearest["lat"]),float(nearest["lon"]))
                if grid is not None and point!=grid:raise ValueError("GRIB grid mismatch")
                grid=point
                v=float(nearest["value"])
                if key=="temp":
                    fields[key]=finite(v-273.15,-90,65)
                else:
                    fields[key]=(a,b,finite(v,0,2000))
            finally:ec.codes_release(g)
    if set(fields)!={"temp",*NOAA_FIELDS.values()}:raise ValueError("Missing NOAA fields")
    return fields

def noaa_retrieve(config,cycle,now,*,download=None,sleep=None):
    """One cycle only; paced regional GRIB2 requests, no future interpolation."""
    import time
    from . import solar_forecast as weather
    if not 46<config["latitude"]<50 or not 30<config["longitude"]<36:
        raise ValueError("Site outside approved regional download")
    issue=datetime.fromtimestamp(cycle,timezone.utc)
    if cycle%21600 or not 0<=now-cycle<=18*3600:raise ValueError("Invalid NOAA cycle")
    first=max(1,int((now-cycle)//3600)-1)
    last=min(NOAA_MAX_LEAD,int((now-cycle)//3600)+100)
    if not 2<=last-first+1<=MAX_PROVIDER_HOURS:raise ValueError("Invalid NOAA horizon")
    opener=weather.build_opener(weather.NoRedirect(),weather.ProxyHandler({}))
    if download is None:
        def download(lead):
            q={"dir":issue.strftime("/gfs.%Y%m%d/%H/atmos"),
                "file":issue.strftime("gfs.t%Hz.")+f"sfluxgrbf{lead:03d}.grib2",
                "lev_surface":"on","lev_2_m_above_ground":"on","subregion":"",
                **NOAA_REGION,**{"var_"+k:"on" for k in ("TMP","DSWRF","VBDSF","VDDSF","NBDSF","NDDSF")}}
            req=weather.Request("https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_sflux.pl?"+weather.urlencode(q),
                headers={"User-Agent":"RAKURS/1.0 regional GFS forecast","Accept":"application/octet-stream"})
            with opener.open(req,timeout=18) as response:
                return noaa_decode(response.read(8_000_001),cycle,lead,config["latitude"],config["longitude"])
    sleep=sleep or time.sleep
    h={"time":[],**{k:[] for k in PROVIDER_UNITS}}
    previous={}
    deadline=time.monotonic()+2100
    for lead in range(first,last+1):
        if lead!=first:sleep(10)
        if time.monotonic()>deadline:raise TimeoutError("NOAA download budget")
        row=download(lead)
        end=cycle+lead*3600
        vals=noaa_components(previous,row,lead,end-3600,config["latitude"],config["longitude"])
        h["time"].append(end)
        for k,v in zip(PROVIDER_FIELDS,vals):h[k].append(v)
        h["temperature_2m"].append(row["temp"])
        previous=row
    return provider_payload({"hourly":h,"hourly_units":dict(PROVIDER_UNITS)})
