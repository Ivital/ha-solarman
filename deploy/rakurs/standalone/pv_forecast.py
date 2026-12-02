"""Independent opt-in irradiance forecast; MET weather remains unchanged."""
from datetime import datetime,timezone
from pathlib import Path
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

CONFIG=Path("/etc/rakurs/pv-forecast.json")
CACHE=Path("/var/cache/rakurs-weather/pv-forecast.json")
MIN_INTERVAL=10800
HISTORY_SECONDS=7*86400
HISTORY_LIMIT=64
MIN_EVALUATION_LEAD=10800

def validate(value,site):
    if not isinstance(value,dict):raise ValueError("Invalid PV config")
    if value.get("enabled") is not True:return None
    provider=value.get("provider")
    if not site or provider not in ("open_meteo_customer","open_meteo_noncommercial") or value.get("terms_accepted") is not True or value.get("external_location_sharing_approved") is not True:
        raise ValueError("PV forecast requires explicit provider approval")
    if provider=="open_meteo_noncommercial" and value.get("noncommercial_use_confirmed") is not True:
        raise ValueError("Noncommercial eligibility must be confirmed")
    key=value.get("api_key") if provider=="open_meteo_customer" else None
    if provider=="open_meteo_customer" and (not isinstance(key,str) or not 1<=len(key)<=256 or any(ord(c)<33 or ord(c)>126 for c in key)):
        raise ValueError("Customer key required")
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
    return {"provider":provider,"api_key":key,"latitude":site["latitude"],"longitude":site["longitude"],"arrays":out}

def load_config(path=None):
    try:
        fd=os.open(path or CONFIG,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"r",encoding="utf-8") as stream:
            st=os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode & 0o037 or st.st_size>8192:
                raise ValueError("Unsafe PV configuration")
            value=json.load(stream)
    except FileNotFoundError:return None
    if isinstance(value,dict) and value.get("enabled") is True:
        profile=pv_profile.load()
        if profile is not None:
            value={**value,"arrays":[{k:v for k,v in a.items() if k!="confirmed"} for a in profile["arrays"]]}
    return validate(value,weather.load_config())

def iso(t):
    return datetime.fromtimestamp(t,timezone.utc).isoformat().replace("+00:00","Z")

def model(payloads,config,now):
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
    return {"issued_at":issued,"rows":rows}

def history_at(history,now):
    """Bound retention, even after errors; do not promote legacy cache to history."""
    if not isinstance(history,list):return []
    return [h for h in history if isinstance(h,dict) and isinstance(h.get("issued_at"),(int,float))
            and now-HISTORY_SECONDS<=h["issued_at"]<=now and isinstance(h.get("rows"),list)][-HISTORY_LIMIT:]

def select_history(history,now):
    """Latest forecast available at least three hours before each completed UTC hour."""
    selected={}
    for h in history_at(history,now):
        issued=h["issued_at"]
        for row in h["rows"]:
            if not isinstance(row,list) or len(row)!=3:continue
            slot,start,value=row
            if (type(slot) is not int or slot not in (1,2) or type(start) is not int or start%3600
                    or start+3600>now or start-issued<MIN_EVALUATION_LEAD
                    or not isinstance(value,(int,float)) or isinstance(value,bool) or not math.isfinite(value) or value<0):
                continue
            key=(slot,start)
            if key not in selected or issued>selected[key]["issued_at"]:
                selected[key]={"issued_at":issued,"forecast_kwh":value}
    return selected

def forecast_history_details(now=None,path=None):
    """Read cache once. Diagnostics expose no provider keys, location or file paths."""
    now=time.time() if now is None else now
    details={"snapshot_count":0,"last_issued_at_utc":None,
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
        identity=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
    except (OSError,ValueError,TypeError,KeyError,OverflowError,AttributeError):
        return result("configuration_error")
    try:
        fd=os.open(path or CACHE,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"r",encoding="utf-8") as stream:
            st=os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size>1_000_000:raise ValueError("Invalid cache")
            cached=json.load(stream)
        if cached.get("identity")!=identity:return result("configuration_changed")
        details["last_success_at_utc"]=safe_stamp(cached.get("at"))
        details["next_attempt_at_utc"]=safe_stamp(cached.get("next"))
        error=cached.get("error")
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
                        or start+3600<=now or start-h["issued_at"]<MIN_EVALUATION_LEAD
                        or not isinstance(value,(int,float)) or isinstance(value,bool) or not math.isfinite(value) or value<0):
                    continue
                future[slot].add(start)
        for entry in details["slots"]:
            slot=entry["slot"]
            entry["completed_hours"]=sum(1 for s,_ in records if s==slot)
            entry["future_hours"]=len(future[slot])
            entry["stored_hours"]=entry["completed_hours"]+entry["future_hours"]
        return result("available" if records else "no_completed_forecasts",records)
    except FileNotFoundError:return result("no_history")
    except (OSError,ValueError,TypeError,KeyError,OverflowError,AttributeError):
        return result("unavailable")


def read_forecast_history(now=None,path=None):
    """Compatibility wrapper: completed causal forecasts only."""
    state,records,_=forecast_history_details(now,path)
    return state,records

def cached_forecast(config,now,path=None,fetch=None):
    path=path or CACHE
    fetch=fetch or weather.retrieve
    identity=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
    # One throttle across workers, including failed requests and geometry changes.
    with open(str(path)+".lock","a",encoding="utf-8") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        try:
            with path.open(encoding="utf-8") as stream:
                raw=stream.read(1_000_001)
            if len(raw)>1_000_000:raise ValueError("Cache too large")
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
                for a in config["arrays"]:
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

def peek_forecast(now=None,path=None):
    """Read a recent authorized forecast only. Never request, lock or write."""
    now=time.time() if now is None else now
    try:
        config=load_config()
        if config is None:return {"state":"not_configured"}
        identity=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
        fd=os.open(path or CACHE,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"r",encoding="utf-8") as stream:
            st=os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size>1_000_000:raise ValueError("Invalid cache")
            cached=json.load(stream)
        at=float(cached["at"])
        if not math.isfinite(at) or not 0<=now-at<=21600 or cached.get("identity")!=identity or cached.get("error"):
            return {"state":"stale_or_unavailable"}
        result=model(cached["payloads"],config,now)
        result["updated_at_utc"]=iso(at)
        return result
    except (OSError,ValueError,TypeError,KeyError,OverflowError,AttributeError):
        return {"state":"unavailable"}


def forecast():
    try:config=load_config()
    except (OSError,ValueError,TypeError,KeyError):return {"state":"configuration_error","arrays":[]}
    if config is None:return {"state":"not_configured","arrays":[]}
    try:return cached_forecast(config,time.time())
    except (OSError,ValueError,TypeError,KeyError,OverflowError):return weather.forecast_unavailable("local_cache_io")
