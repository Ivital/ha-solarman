"""Independent opt-in irradiance forecast; MET weather remains unchanged."""
import argparse
from datetime import datetime,timezone
from pathlib import Path
import grp
import sys
import fcntl
import hashlib
import json
import math
import os
import stat
import tempfile
import time
from urllib.error import HTTPError

from . import solar_forecast as weather
from . import pv_profile
from . import pv_topology_forecast as topology_forecast

CONFIG=Path("/etc/rakurs/pv-forecast.json")
CACHE=Path("/var/cache/rakurs-weather/pv-forecast.json")
MIN_INTERVAL=10800
HISTORY_SECONDS=30*86400
HISTORY_LIMIT=256
MAX_CACHE_BYTES=2_000_000
LEAD_BANDS={"all":(3,48),"3-6":(3,6),"6-12":(6,12),"12-24":(12,24),"24-48":(24,48)}
MIN_EVALUATION_LEAD=10800

def approved_provider(value,site):
    if not isinstance(value,dict):raise ValueError("Invalid PV config")
    if value.get("enabled") is not True:return None
    provider=value.get("provider")
    if provider==topology_forecast.NOAA_PROVIDER:
        if not site or value.get("model_basis")!="physical_topology" or value.get("regional_download_approved") is not True:
            raise ValueError("Explicit regional NOAA approval required")
        if set(value)&{"api_key","terms_accepted","external_location_sharing_approved","noncommercial_use_confirmed"}:
            raise ValueError("Conflicting NOAA provider declarations")
        lat=weather.bounded(site["latitude"],-90,90);lon=weather.bounded(site["longitude"],-180,180)
        if not 46<lat<50 or not 30<lon<36:raise ValueError("Site outside NOAA region")
        return {"provider":provider,"api_key":None,"latitude":lat,"longitude":lon}
    if not site or provider not in ("open_meteo_customer","open_meteo_noncommercial") or value.get("terms_accepted") is not True or value.get("external_location_sharing_approved") is not True:
        raise ValueError("PV forecast requires explicit provider approval")
    if provider=="open_meteo_noncommercial" and value.get("noncommercial_use_confirmed") is not True:
        raise ValueError("Noncommercial eligibility must be confirmed")
    key=value.get("api_key") if provider=="open_meteo_customer" else None
    if provider=="open_meteo_customer" and (not isinstance(key,str) or not 1<=len(key)<=256 or any(ord(c)<33 or ord(c)>126 for c in key)):
        raise ValueError("Customer key required")
    return {"provider":provider,"api_key":key,"latitude":weather.bounded(site["latitude"],-90,90),"longitude":weather.bounded(site["longitude"],-180,180)}

def validate(value,site):
    approved=approved_provider(value,site)
    if approved is None:return None
    arrays=value.get("arrays")
    if not isinstance(arrays,list) or len(arrays)!=2 or any(not isinstance(a,dict) or type(a.get("slot")) is not int for a in arrays) or {a["slot"] for a in arrays}!={1,2}:
        raise ValueError("Two arrays required")
    out=[]
    for a in sorted(arrays,key=lambda a:a["slot"]):
        b=weather.bounded
        az=b(a.get("azimuth"),0,360)%360
        kwp=None if a.get("kwp") is None else b(a["kwp"],.01,1000)
        cap=None if a.get("ac_limit_kw") is None else b(a["ac_limit_kw"],.01,20)
        if cap is not None and kwp is None:raise ValueError("AC limit requires DC capacity")
        out.append({"slot":a["slot"],"tilt":b(a.get("tilt"),0,90),"azimuth":az,
                    "kwp":kwp,"ac_limit_kw":cap,"performance_ratio":b(a.get("performance_ratio"),.1,1)})
    return {**approved,"arrays":out}


def topology_config(value,profile,site,topology):
    approved=approved_provider(value,site)
    if approved is None:return None
    if profile is None or topology is None:raise ValueError("Physical topology and engineering profile required")
    topology=pv_profile.validate_topology(topology)
    profile=pv_profile.validate(profile)
    summary=pv_profile.topology_summary(topology)
    if summary["orientation_state"]!="confirmed" and value.get("accept_provisional_orientation") is not True:
        raise ValueError("Explicit acceptance of provisional geometry required")
    if any(a["kwp"]<=0 for a in summary["inverters"]):raise ValueError("Both physical inverter capacities required")
    return {**approved,"model_basis":"physical_topology","topology":topology,"profile":profile,
            "arrays":[{"slot":a["slot"],"kwp":a["kwp"]} for a in summary["inverters"]]}

def read_raw_config(path=None):
    try:
        fd=os.open(path or CONFIG,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"r",encoding="utf-8") as stream:
            st=os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode & 0o037 or st.st_size>8192:
                raise ValueError("Unsafe PV configuration")
            value=json.load(stream)
            if not isinstance(value,dict):raise ValueError("Invalid PV configuration")
            return value
    except FileNotFoundError:return None


def load_config(path=None):
    value=read_raw_config(path)
    if value is None or value.get("enabled") is not True:return None
    profile=pv_profile.load()
    if value.get("model_basis")=="physical_topology":
        return topology_config(value,profile,weather.load_config(),pv_profile.load_topology())
    if value.get("model_basis") not in (None,"legacy_gti"):raise ValueError("Unknown forecast basis")
    if profile is not None:
        value={**value,"arrays":[{k:v for k,v in a.items() if k!="confirmed"} for a in profile["arrays"]]}
    return validate(value,weather.load_config())


def forecast_readiness():
    """Local-only, sanitized readiness independent of forecast activation."""
    required={"tilt","azimuth","kwp"}
    result={"site_state":"not_configured","profile_state":"not_configured",
            "forecast_state":"not_configured","slots":[{"slot":s,"confirmed_fields":[],"missing_fields":sorted(required)} for s in (1,2)]}
    try:
        site=weather.load_config()
        if site is not None:result["site_state"]="configured"
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        result["site_state"]="configuration_error"
    try:
        profile=pv_profile.load()
        if profile is not None:
            result["profile_state"]="configured"
            result["slots"]=[{"slot":a["slot"],"confirmed_fields":sorted(set(a["confirmed"])&required),
                              "missing_fields":sorted(required-set(a["confirmed"])),"provider_tilt_supported":a["tilt"]<=90} for a in profile["arrays"]]
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        result["profile_state"]="configuration_error"
    try:
        if load_config() is not None:result["forecast_state"]="configured"
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        result["forecast_state"]="configuration_error"
    try:
        topology=pv_profile.load_topology()
        if topology is not None:
            summary=pv_profile.topology_summary(topology)
            result["physical_topology"]={"state":"configured","orientation_state":summary["orientation_state"],
                "total_kwp":summary["total_kwp"],"inverters":summary["inverters"],
                "active_mppt":sum(t["strings"]>0 for t in summary["trackers"]),
                "local_tilt_supported":True,"requires_provisional_acceptance":summary["orientation_state"]!="confirmed",
                "ready_to_configure":result["site_state"]=="configured" and result["profile_state"]=="configured" and all(a["kwp"]>0 for a in summary["inverters"])}
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        result["physical_topology"]={"state":"configuration_error"}
    result["ready_to_configure"]=result["site_state"]=="configured" and result["profile_state"]=="configured" and all(not a["missing_fields"] and a.get("provider_tilt_supported",False) for a in result["slots"])
    return result


def provisioned_config(raw,profile,site,topology=None):
    """Build a root-provisioned configuration; no default approvals or hardware."""
    if not isinstance(raw,dict) or type(raw.get("enabled")) is not bool:raise ValueError("Explicit enabled required")
    if raw["enabled"] is False:
        if set(raw)!={"enabled"}:raise ValueError("Disable requires only enabled=false")
        return {"enabled":False}
    allowed={"enabled","provider","terms_accepted","external_location_sharing_approved","noncommercial_use_confirmed","api_key","model_basis","accept_provisional_orientation","regional_download_approved"}
    if set(raw)-allowed:raise ValueError("Unexpected forecast configuration fields")
    if raw.get("model_basis")=="physical_topology":
        if raw.get("provider")=="open_meteo_customer" and "noncommercial_use_confirmed" in raw:raise ValueError("Conflicting provider declarations")
        if raw.get("provider")=="open_meteo_noncommercial" and "api_key" in raw:raise ValueError("Unexpected API key")
        topology_config(raw,profile,site,topology)
        return dict(raw)
    if raw.get("model_basis") not in (None,"legacy_gti") or "accept_provisional_orientation" in raw:raise ValueError("Invalid forecast basis")
    if profile is None:raise ValueError("PV engineering profile required")
    profile=pv_profile.validate(profile)
    if any(not {"tilt","azimuth","kwp"}<=set(a["confirmed"]) for a in profile["arrays"]):
        raise ValueError("Both array geometries and DC capacities must be confirmed")
    if raw.get("provider")=="open_meteo_customer" and "noncommercial_use_confirmed" in raw:
        raise ValueError("Conflicting provider declarations")
    if raw.get("provider")=="open_meteo_noncommercial" and "api_key" in raw:
        raise ValueError("Unexpected API key")
    value={**raw,"arrays":[{k:v for k,v in a.items() if k!="confirmed"} for a in profile["arrays"]]}
    if validate(value,site) is None:raise ValueError("Invalid enabled configuration")
    return value


def publish_config(value,path=None):
    """Atomic root-owned publication, never invoked by web routes."""
    path=path or CONFIG
    if os.geteuid()!=0:raise PermissionError("Root required")
    directory=path.parent.lstat()
    if not stat.S_ISDIR(directory.st_mode) or directory.st_uid!=0 or directory.st_mode & 0o022:
        raise ValueError("Unsafe configuration directory")
    fd=os.open(str(path)+".lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    with os.fdopen(fd,"a") as lock:
        st=os.fstat(lock.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode & 0o077:raise ValueError("Unsafe configuration lock")
        fcntl.flock(lock,fcntl.LOCK_EX)
        if read_raw_config(path)==value:return False
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,prefix=".pv-forecast-",delete=False) as stream:
            tmp=Path(stream.name)
            try:
                json.dump(value,stream,indent=2,allow_nan=False)
                stream.write("\n");stream.flush()
                os.fchown(stream.fileno(),0,grp.getgrnam("rakurs").gr_gid)
                os.fchmod(stream.fileno(),0o640);os.fsync(stream.fileno())
            except BaseException:
                tmp.unlink(missing_ok=True);raise
        try:
            os.replace(tmp,path)
            fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
        finally:tmp.unlink(missing_ok=True)
    return True


def scheduled_refresh(check=False):
    """Explicitly installed timer; share the existing lock and provider throttle.
    No database, Modbus, inferred hardware, credentials or URLs in diagnostics.
    """
    try:
        config=load_config()
        if config is None:
            return {"state":"not_configured"}
        profile=pv_profile.load()
        required={"tilt","azimuth","kwp"}
        if config.get("model_basis")!="physical_topology" and (profile is None or any(not required<=set(a["confirmed"]) for a in profile["arrays"]) or any(a["kwp"] is None for a in config["arrays"])):
            return {"state":"profile_not_confirmed"}
        if config.get("provider")==topology_forecast.NOAA_PROVIDER:
            import eccodes
            if check:return {"state":"ready"}
            result=noaa_refresh(config)
        else:
            if check:return {"state":"ready"}
            result=cached_forecast(config,time.time())
        state=result.get("state")
        reason=result.get("reason_code")
        allowed={"refresh_interrupted","provider_throttle","provider_http_error","provider_connection","provider_payload","configuration_changed","cached_failure","local_cache_io"}
        return {"state":"available" if state=="available" else "unavailable",
                "reason_code":reason if reason in allowed else None,
                "common_hours":int(result.get("common_hours",0))}
    except (OSError,ValueError,TypeError,KeyError,OverflowError,AttributeError,ImportError):
        return {"state":"configuration_or_cache_error"}


def main():
    parser=argparse.ArgumentParser(description="Local PV forecast readiness, provisioning and opt-in scheduled refresh")
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--show",action="store_true")
    mode.add_argument("--check",action="store_true")
    mode.add_argument("--apply",action="store_true")
    mode.add_argument("--check-refresh",action="store_true")
    mode.add_argument("--refresh",action="store_true")
    args=parser.parse_args()
    if args.refresh or args.check_refresh:
        result=scheduled_refresh(check=args.check_refresh)
        print("PV_SCHEDULED_REFRESH="+json.dumps(result,sort_keys=True),flush=True)
        if result["state"] not in ({"ready"} if args.check_refresh else {"available","not_configured","profile_not_confirmed"}):
            raise SystemExit(2)
        return
    if args.show:
        print(json.dumps(forecast_readiness(),ensure_ascii=False,indent=2))
        return
    try:
        raw=sys.stdin.read(8193)
        if len(raw)>8192:raise ValueError("Input too large")
        value=json.loads(raw)
        disabled=isinstance(value,dict) and value.get("enabled") is False
        topology=pv_profile.load_topology() if not disabled and isinstance(value,dict) and value.get("model_basis")=="physical_topology" else None
        config=provisioned_config(value,None if disabled else pv_profile.load(),None if disabled else weather.load_config(),topology)
        if args.apply:print("PV_FORECAST_CONFIG="+("UPDATED" if publish_config(config) else "UNCHANGED"))
        else:print("PV_FORECAST_CONFIG_CHECK=PASS")
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        raise SystemExit("PV_FORECAST_CONFIG=REJECTED") from None
    print("PROVIDER_REQUESTS=0 MYSQL_WRITES=0 MODBUS_COMMANDS=0")


def iso(t):
    return datetime.fromtimestamp(t,timezone.utc).isoformat().replace("+00:00","Z")

def model(payloads,config,now):
    if config.get("model_basis")=="physical_topology":
        if len(payloads)!=1:raise ValueError("Expected single resource payload")
        return topology_forecast.provider_model(payloads[0],config,now)
    first=(int(now)//3600+1)*3600
    expected=list(range(first,first+48*3600,3600))
    arrays=[]
    for payload,a in zip(payloads,config["arrays"],strict=True):
        h=payload["hourly"]
        if payload.get("hourly_units",{}).get("global_tilted_irradiance")!="W/m²":
            raise ValueError("Unexpected GTI units")
        stamps,irr=h["time"],h["global_tilted_irradiance"]
        if not isinstance(stamps,list) or not isinstance(irr,list) or len(stamps)!=len(irr) or len(stamps)>80 or any(type(t) is not int or t%3600 for t in stamps) or len(set(stamps))!=len(stamps):
            raise ValueError("Invalid GTI timestamps")
        by_start={t-3600:v for t,v in zip(stamps,irr)}
        hours=[]
        for t in expected:
            v=by_start.get(t)
            try:v=weather.bounded(v,0,2000)
            except (ValueError,TypeError):v=None
            specific=None if v is None else v/1000*a["performance_ratio"]
            kw=None if specific is None or a["kwp"] is None else specific*a["kwp"]
            if kw is not None and a["ac_limit_kw"] is not None:kw=min(kw,a["ac_limit_kw"])
            hours.append({"start_utc":iso(t),"end_utc":iso(t+3600),"gti_w_m2":v,
                          "specific_kwh_kwp":None if specific is None else round(specific,6),
                          "kw":None if kw is None else round(kw,6)})
        valid=[r for r in hours if r["specific_kwh_kwp"] is not None]
        arrays.append({"slot":a["slot"],"tilt":a["tilt"],"azimuth":a["azimuth"],
                       "kwp":a["kwp"],"performance_ratio":a["performance_ratio"],"ac_limit_kw":a["ac_limit_kw"],
                       "coverage_hours":len(valid),"hours":hours,
                       "specific_kwh_kwp":round(sum(r["specific_kwh_kwp"] for r in valid),6) if valid else None,
                       "estimated_kwh":round(sum(r["kw"] for r in valid),6) if valid and a["kwp"] is not None else None})
    common=[i for i in range(48) if all(a["hours"][i]["specific_kwh_kwp"] is not None for a in arrays)]
    absolute=all(a["kwp"] is not None for a in arrays)
    return {"state":"available" if common else "unavailable","provider":"Open-Meteo","expected_hours":48,
            "common_hours":len(common),"complete":len(common)==48,"arrays":arrays,
            "estimated_kwh":round(sum(a["hours"][i]["kw"] for a in arrays for i in common),6) if absolute and common else None,
            "method":"provider GTI preceding-hour mean; isotropic sky, albedo 0.2; configured PR; optional AC cap"}

def save(path,value):
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,delete=False) as stream:
        name=stream.name
        try:
            json.dump(value,stream,separators=(",",":"),allow_nan=False)
            stream.flush();os.fsync(stream.fileno())
        except BaseException:
            os.unlink(name);raise
    try:os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)

def forecast_snapshot(result,issued_at):
    """Persist only predictions actually available when the provider replied."""
    issued=float(issued_at)
    rows=[]
    for a in result["arrays"]:
        for h in a["hours"]:
            start=int(datetime.fromisoformat(h["start_utc"].replace("Z","+00:00")).timestamp())
            kw=h["kw"]
            if start>=issued+MIN_EVALUATION_LEAD and kw is not None:
                rows.append([a["slot"],start,kw])
    snapshot={"issued_at":issued,"rows":rows}
    if result.get("provider")=="NOAA GFS" and result.get("model_basis")=="physical_topology":
        tracker_rows=[]
        for h in result["hours"]:
            start=int(datetime.fromisoformat(h["start_utc"].replace("Z","+00:00")).timestamp())
            if not lead_matches(issued,start):continue
            for t in h["trackers"]:
                value=t["estimated_kwh"]
                if value is not None:
                    tracker_rows.append([t["slot"],t["mppt"],start,t["kwp"],value])
        snapshot["mppt_rows"]=tracker_rows
    return snapshot

def history_at(history,now):
    """Bound retention, even after errors; do not promote legacy cache to history."""
    if not isinstance(history,list):return []
    return [h for h in history if isinstance(h,dict) and isinstance(h.get("issued_at"),(int,float))
            and now-HISTORY_SECONDS<=h["issued_at"]<=now and isinstance(h.get("rows"),list)][-HISTORY_LIMIT:]

def lead_matches(issued,start,band="all"):
    low,high=LEAD_BANDS[band]
    lead=start-issued
    return low*3600<=lead and (lead<high*3600 or (high==48 and lead==high*3600))


def select_history(history,now,lead_band="all"):
    """Latest causal forecast within the selected nonoverlapping lead interval."""
    if lead_band not in LEAD_BANDS:raise ValueError("Invalid lead band")
    selected={}
    for h in history_at(history,now):
        issued=h["issued_at"]
        for row in h["rows"]:
            if not isinstance(row,list) or len(row)!=3:continue
            slot,start,value=row
            if (type(slot) is not int or slot not in (1,2) or type(start) is not int or start%3600
                    or start+3600>now or not lead_matches(issued,start,lead_band)
                    or not isinstance(value,(int,float)) or isinstance(value,bool) or not math.isfinite(value) or value<0):
                continue
            key=(slot,start)
            if key not in selected or issued>selected[key]["issued_at"]:
                selected[key]={"issued_at":issued,"forecast_kwh":value}
    return selected

def forecast_history_details(now=None,path=None,lead_band="all"):
    """Read cache once. Diagnostics expose no provider keys, location or file paths."""
    now=time.time() if now is None else now
    if lead_band not in LEAD_BANDS:raise ValueError("Invalid lead band")
    details={"retention_days":HISTORY_SECONDS//86400,"snapshot_limit":HISTORY_LIMIT,"lead_band":lead_band,
             "snapshot_count":0,"last_issued_at_utc":None,
             "last_success_at_utc":None,"next_attempt_at_utc":None,
             "refresh_error":None,"absolute_capacity_slots":[],
             "slots":[{"slot":s,"stored_hours":0,"completed_hours":0,"future_hours":0} for s in (1,2)]}
    def result(state,records=None):
        return state,records or {},details
    def safe_stamp(value):
        if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value):
            try:return iso(value)
            except (ValueError,OverflowError,OSError):pass
        return None
    try:
        config=load_config()
        if config is None:return result("not_configured")
        details["absolute_capacity_slots"]=[a["slot"] for a in config["arrays"] if a.get("kwp") is not None]
        details["provider"]=config.get("provider")
        details["model_basis"]=config.get("model_basis","legacy_gti")
        if details["model_basis"]=="physical_topology":
            summary=pv_profile.topology_summary(config["topology"])
            details["physical_total_kwp"]=summary["total_kwp"]
            details["orientation_state"]=summary["orientation_state"]
        identity=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
    except (OSError,ValueError,TypeError,KeyError,OverflowError,AttributeError):
        return result("configuration_error")
    try:
        fd=os.open(path or CACHE,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"r",encoding="utf-8") as stream:
            st=os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size>MAX_CACHE_BYTES:raise ValueError("Invalid cache")
            cached=json.load(stream)
        if cached.get("identity")!=identity:return result("configuration_changed")
        details["last_success_at_utc"]=safe_stamp(cached.get("at"))
        details["next_attempt_at_utc"]=safe_stamp(cached.get("next"))
        error=cached.get("refresh_error") or cached.get("error")
        details["refresh_error"]=error if error in ("refresh_interrupted","provider_throttle","provider_http_error","provider_connection","provider_payload") else ("cached_failure" if error else None)
        history=history_at(cached.get("history",[]),now)
        details["snapshot_count"]=len(history)
        if history:details["last_issued_at_utc"]=safe_stamp(max(h["issued_at"] for h in history))
        records=select_history(history,now)
        # Future predictions are counted separately, never returned for accuracy.
        future={s:set() for s in (1,2)}
        for h in history:
            for row in h["rows"]:
                if not isinstance(row,list) or len(row)!=3:continue
                slot,start,value=row
                if (type(slot) is not int or slot not in (1,2) or type(start) is not int or start%3600
                        or start+3600<=now or not lead_matches(h["issued_at"],start)
                        or not isinstance(value,(int,float)) or isinstance(value,bool) or not math.isfinite(value) or value<0):
                    continue
                future[slot].add(start)
        for entry in details["slots"]:
            slot=entry["slot"]
            entry["completed_hours"]=sum(1 for s,_ in records if s==slot)
            entry["future_hours"]=len(future[slot])
            entry["stored_hours"]=entry["completed_hours"]+entry["future_hours"]
        filtered=records if lead_band=="all" else select_history(history,now,lead_band)
        return result("available" if filtered else "no_completed_forecasts",filtered)
    except FileNotFoundError:return result("no_history")
    except (OSError,ValueError,TypeError,KeyError,OverflowError,AttributeError):
        return result("unavailable")


def read_forecast_history(now=None,path=None):
    """Compatibility wrapper: completed causal forecasts only."""
    state,records,_=forecast_history_details(now,path)
    return state,records

def cached_forecast(config,now,path=None,fetch=None):
    if config.get("provider")==topology_forecast.NOAA_PROVIDER:
        raise ValueError("NOAA is worker-only")
    path=path or CACHE
    topology_mode=config.get("model_basis")=="physical_topology"
    fetch=fetch or (topology_forecast.retrieve if topology_mode else weather.retrieve)
    identity=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
    # One throttle across workers, including failed requests and geometry changes.
    with open(str(path)+".lock","a",encoding="utf-8") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        try:
            with path.open(encoding="utf-8") as stream:
                raw=stream.read(MAX_CACHE_BYTES+1)
            if len(raw)>MAX_CACHE_BYTES:raise ValueError("Cache too large")
            cached=json.loads(raw)
            if not isinstance(cached,dict):cached={}
        except (OSError,ValueError,TypeError):cached={}
        now=time.time()
        try:next_at=max(float(cached.get("next",0)),float(cached.get("attempted_at",0))+MIN_INTERVAL)
        except (ValueError,TypeError):next_at=0
        if now>=next_at:
            history=history_at(cached.get("history",[]),now) if cached.get("identity")==identity else []
            cached={"identity":identity,"attempted_at":now,"next":now+MIN_INTERVAL,"error":"refresh_interrupted","history":history}
            save(path,cached)
            try:
                payloads=[]
                if topology_mode:
                    payloads.append(topology_forecast.provider_payload(fetch(config,None)))
                for a in ([] if topology_mode else config["arrays"]):
                    # Convert north-clockwise azimuth to Open-Meteo south-zero.
                    remote={**a,"azimuth":a["azimuth"]-180}
                    payload=fetch(config,remote)
                    # Store only the two GTI columns, never request credentials or coordinates.
                    payloads.append({"hourly":{"time":payload["hourly"]["time"],"global_tilted_irradiance":payload["hourly"]["global_tilted_irradiance"]},
                                     "hourly_units":{"global_tilted_irradiance":payload["hourly_units"]["global_tilted_irradiance"]}})
                model(payloads,config,now)
                issued=time.time()
                snapshot=forecast_snapshot(model(payloads,config,issued),issued)
                cached.update(payloads=payloads,at=issued,error=None,history=history_at(history+[snapshot],issued))
            except HTTPError as exc:
                cached["error"]="provider_throttle" if exc.code==429 else "provider_http_error"
                try:cached["next"]=max(cached["next"],now+int(exc.headers.get("Retry-After","0")))
                except (TypeError,ValueError,AttributeError):pass
            except OSError:cached["error"]="provider_connection"
            except (ValueError,TypeError,KeyError):cached["error"]="provider_payload"
            save(path,cached)
        if cached.get("identity")!=identity:return weather.forecast_unavailable("configuration_changed",cached.get("next"))
        if cached.get("error") or not cached.get("payloads"):
            reason=cached.get("error")
            if reason not in ("refresh_interrupted","provider_throttle","provider_http_error","provider_connection","provider_payload"):reason="cached_failure"
            return weather.forecast_unavailable(reason,cached.get("next"))
        result=model(cached["payloads"],config,now)
        result.update(updated_at_utc=iso(cached["at"]),retry_at_utc=iso(cached["next"]))
        return result

def archive_issue(result,issued,cycle,config,payload):
    """Best-effort copy into the append-only forecast archive; never fails a refresh."""
    import sqlite3
    from . import forecast_archive
    try:
        forecast_archive.record_pv(result,issued,cycle,config,payload)
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError):
        pass

def noaa_refresh(config,path=None,fetch=None):
    """Single autonomous publisher. Retain a still-fresh last good cycle on errors."""
    path=path or CACHE
    fetch=fetch or topology_forecast.noaa_retrieve
    identity=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
    with open(str(path)+".lock","a",encoding="utf-8") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        now=time.time()
        try:
            with path.open(encoding="utf-8") as stream:
                raw=stream.read(MAX_CACHE_BYTES+1)
            cached=json.loads(raw) if len(raw)<=MAX_CACHE_BYTES else {}
            if not isinstance(cached,dict):cached={}
        except (OSError,ValueError,TypeError):cached={}
        if cached.get("identity")!=identity:cached={}
        cycle=topology_forecast.noaa_cycle(now)
        if cached.get("model_cycle")!=cycle and now>=cached.get("next",0):
            # Write attempt receipt, but retain previous payload during download.
            cached.update(identity=identity,next=now+10800,attempted_at=now,refresh_error="refresh_interrupted")
            save(path,cached)
            try:
                payload=fetch(config,cycle,now)
                issued=time.time()
                result=topology_forecast.provider_model(payload,config,issued)
                extended=topology_forecast.provider_model(payload,config,issued,planning=True)
                # A successful download is not necessarily a useful forecast.
                if result.get("common_hours",0)<36 or extended.get("common_hours",0)<72:
                    raise ValueError("Insufficient NOAA forecast coverage")
                history=history_at(cached.get("history",[]),issued)
                snapshot=forecast_snapshot(result,issued)
                snapshot["model_cycle"]=cycle
                cached.update(payloads=[payload],at=issued,model_cycle=cycle,error=None,
                              refresh_error=None,history=history_at(history+[snapshot],issued))
                # Preserve the original cache bound and inverter history format.
                # Trim oldest complete snapshots only, never regenerate a past forecast.
                while len(json.dumps(cached,separators=(",",":"),allow_nan=False).encode())>MAX_CACHE_BYTES:
                    if len(cached["history"])<=1:raise ValueError("Oversized forecast cache")
                    cached["history"].pop(0)
                archive_issue(result,issued,cycle,config,payload)
            except HTTPError as exc:
                cached["refresh_error"]="provider_throttle" if exc.code==429 else "provider_http_error"
                try:cached["next"]=max(cached["next"],now+int(exc.headers.get("Retry-After","0")))
                except (TypeError,ValueError,AttributeError):pass
            except OSError:cached["refresh_error"]="provider_connection"
            except (ValueError,TypeError,KeyError,RuntimeError):cached["refresh_error"]="provider_payload"
            save(path,cached)
        at=cached.get("at")
        old=cached.get("model_cycle")
        if not isinstance(at,(int,float)) or type(old) is not int or not 0<=time.time()-at<=32400 or not 0<=time.time()-old<=18*3600:
            return {"state":"unavailable","reason_code":cached.get("refresh_error")}
        result=topology_forecast.provider_model(cached["payloads"][0],config,time.time())
        result["reason_code"]=cached.get("refresh_error")
        return result


def peek_forecast(now=None,path=None,*,planning=False):
    """Read a recent authorized forecast only. Never request, lock or write."""
    now=time.time() if now is None else now
    try:
        config=load_config()
        if config is None:return {"state":"not_configured"}
        identity=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
        fd=os.open(path or CACHE,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"r",encoding="utf-8") as stream:
            st=os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size>MAX_CACHE_BYTES:raise ValueError("Invalid cache")
            cached=json.load(stream)
        at=float(cached["at"])
        noaa=config.get("provider")==topology_forecast.NOAA_PROVIDER
        if noaa:
            cycle=cached.get("model_cycle")
            if type(cycle) is not int or cycle%21600 or not 0<=now-cycle<=18*3600:return {"state":"stale_or_unavailable"}
        if not math.isfinite(at) or not 0<=now-at<=(32400 if noaa else 21600) or cached.get("identity")!=identity or cached.get("error"):
            return {"state":"stale_or_unavailable"}
        if planning and config.get("model_basis")=="physical_topology":
            payloads=cached["payloads"]
            if len(payloads)!=1:raise ValueError("Expected single resource payload")
            result=topology_forecast.provider_model(payloads[0],config,now,planning=True)
        else:
            result=model(cached["payloads"],config,now)
        result["updated_at_utc"]=iso(at)
        if noaa:
            result.update(model_cycle_utc=iso(cycle),refresh_error=cached.get("refresh_error"),cache_age_seconds=round(now-at),retry_at_utc=iso(cached.get("next",at)))
        return result
    except (OSError,ValueError,TypeError,KeyError,OverflowError,AttributeError):
        return {"state":"unavailable"}


def planning_energy(report):
    """Only complete hourly forecasts from both inverter branches.

    Reject duplicate times, noncanonical UTC intervals and invalid numbers.
    Missing forecasts are not a zero-production scenario.
    """
    if not isinstance(report,dict) or report.get("state")!="available":return {}
    arrays=report.get("arrays")
    if (not isinstance(arrays,list) or len(arrays)!=2 or
        any(not isinstance(a,dict) or type(a.get("slot")) is not int for a in arrays) or
        {a["slot"] for a in arrays}!={1,2}):return {}
    extended=(report.get("model_basis")=="physical_topology" and
              report.get("power_scope")=="dc_pv_potential" and
              report.get("planning_lookahead_hours")==topology_forecast.PLANNING_LOOKAHEAD_HOURS)
    limit=topology_forecast.PLANNING_LOOKAHEAD_HOURS if extended else 48
    by_slot={}
    for a in arrays:
        values={}
        hours=a.get("hours")
        if not isinstance(hours,list) or len(hours)>limit:return {}
        for h in hours:
            if not isinstance(h,dict):return {}
            stamp=h.get("start_utc")
            if not isinstance(stamp,str) or stamp in values:return {}
            try:
                start=datetime.fromisoformat(stamp.replace("Z","+00:00"))
                end=datetime.fromisoformat(h["end_utc"].replace("Z","+00:00"))
                if start.utcoffset() is None or end.utcoffset() is None or start.timestamp()%3600 or end.timestamp()-start.timestamp()!=3600:
                    return {}
                if iso(start.timestamp())!=stamp:return {}
            except (ValueError,TypeError,KeyError,AttributeError,OverflowError,OSError):return {}
            v=h.get("kw")
            values[stamp]=float(v) if isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) and 0<=v<=2000 else None
        by_slot[a["slot"]]=values
    return {t:x+by_slot[2][t] for t,x in by_slot[1].items() if x is not None and by_slot[2].get(t) is not None}


def forecast():
    try:config=load_config()
    except (OSError,ValueError,TypeError,KeyError):return {"state":"configuration_error","arrays":[],"readiness":forecast_readiness()}
    if config is None:return {"state":"not_configured","arrays":[],"readiness":forecast_readiness()}
    if config.get("provider")==topology_forecast.NOAA_PROVIDER:
        result=peek_forecast()
        return {**result,"arrays":result.get("arrays",[]),"provider":"NOAA GFS"}
    try:return cached_forecast(config,time.time())
    except (OSError,ValueError,TypeError,KeyError,OverflowError):return weather.forecast_unavailable("local_cache_io")


if __name__=="__main__":
    main()
