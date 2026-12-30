"""Optional weather-based PV potential; separate from MySQL observations.
No request is sent until a root-provisioned configuration explicitly enables it.
Open-Meteo GTI is a preceding-hour mean. No guessed coordinates or DC capacity.
"""
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler
from urllib.parse import urlencode
from concurrent.futures import ThreadPoolExecutor
from math import isfinite
import json
import os
import stat
import threading
import time
import fcntl
import gzip
import io
import tempfile
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from math import trunc

CONFIG = Path("/etc/rakurs/solar_forecast.json")
_CACHE = {}
_LOCK = threading.Lock()
TTL = 1800
# Instantaneous weather at end_utc; precipitation/snow/GTI cover the preceding hour.
WEATHER_FIELDS = {
    "temperature_2m": ("°C", -90, 65),
    "cloud_cover": ("%", 0, 100),
    "precipitation": ("mm", 0, 500),
    "snowfall": ("cm", 0, 500),
    "wind_speed_10m": ("km/h", 0, 400),
    "wind_gusts_10m": ("km/h", 0, 500),
    "global_tilted_irradiance": ("W/m²", 0, 2000),
}

def bounded(value, lo, hi):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not isfinite(value) or not lo <= value <= hi:
        raise ValueError("Invalid forecast setting")
    return float(value)

def validate(config):
    if not isinstance(config,dict) or config.get("enabled") is not True:
        return None
    provider=config.get("provider")
    if provider not in ("open_meteo_noncommercial","open_meteo_customer","met_norway") or config.get("external_location_sharing_approved") is not True:
        raise ValueError("Provider and location sharing require explicit approval")
    if provider=="met_norway":
        if config.get("terms_accepted") is not True:
            raise ValueError("MET Norway terms require administrator acceptance")
        contact=config.get("contact")
        if not isinstance(contact,str) or not contact.startswith("https://") or not 12<=len(contact)<=200 or any(ord(c)<33 or ord(c)>126 for c in contact):
            raise ValueError("MET Norway requires a valid contact website")
        return {"provider":provider,"contact":contact,"latitude":bounded(config.get("latitude"),-90,90),"longitude":bounded(config.get("longitude"),-180,180),"arrays":[]}
    key=config.get("api_key")
    if provider=="open_meteo_customer" and (not isinstance(key,str) or not 1<=len(key)<=256):
        raise ValueError("Missing customer API key")
    arrays=config.get("arrays")
    if not isinstance(arrays,list) or len(arrays)!=2 or {a.get("slot") for a in arrays if isinstance(a,dict)}!={1,2}:
        raise ValueError("Exactly two configured PV arrays required")
    result={"provider":provider,"api_key":key if provider=="open_meteo_customer" else None,
            "latitude":bounded(config.get("latitude"),-90,90),"longitude":bounded(config.get("longitude"),-180,180),"arrays":[]}
    for a in sorted(arrays,key=lambda a:a["slot"]):
        result["arrays"].append({"slot":a["slot"],"kwp":bounded(a.get("kwp"),0.01,1000),
          "tilt":bounded(a.get("tilt"),0,90),"azimuth":bounded(a.get("azimuth"),-180,180),
          "performance_ratio":bounded(a.get("performance_ratio"),0.1,1),
          "ac_limit_kw":bounded(a.get("ac_limit_kw"),0.01,20)})
    return result

def load_config(path=CONFIG):
    try:
        with path.open("r",encoding="utf-8") as stream:
            meta=os.fstat(stream.fileno())
            if meta.st_uid!=0 or not stat.S_ISREG(meta.st_mode) or meta.st_mode & 0o037:
                raise ValueError("Forecast config must be root-owned and not world accessible")
            if meta.st_size>8192:
                raise ValueError("Forecast config too large")
            return validate(json.load(stream))
    except FileNotFoundError:
        return None

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def retrieve(config,array):
    host="customer-api.open-meteo.com" if config["provider"]=="open_meteo_customer" else "api.open-meteo.com"
    params={"latitude":config["latitude"],"longitude":config["longitude"],
            "tilt":array["tilt"],"azimuth":array["azimuth"],
            "hourly":",".join(WEATHER_FIELDS),"temperature_unit":"celsius","wind_speed_unit":"kmh","precipitation_unit":"mm","timeformat":"unixtime","timezone":"UTC","forecast_hours":74}
    if config["api_key"]:
        params["apikey"]=config["api_key"]
    # Fixed hosts, no proxy/redirect to unexpected locations. No user-supplied URL.
    req=Request("https://"+host+"/v1/forecast?"+urlencode(params),headers={"User-Agent":"RAKURS forecast/1"})
    with build_opener(NoRedirect(),ProxyHandler({})).open(req,timeout=4) as response:
        raw=response.read(100001)
    if len(raw)>100000:
        raise ValueError("Forecast payload too large")
    return json.loads(raw)

def model_array(payload,array,now):
    h=payload["hourly"]
    if payload.get("hourly_units",{}).get("global_tilted_irradiance")!="W/m²":
        raise ValueError("Unexpected radiation units")
    stamps,rad=h["time"],h["global_tilted_irradiance"]
    if len(stamps)!=len(rad) or len(stamps)>80:
        raise ValueError("Invalid forecast length")
    first=(int(now)//3600+1)*3600
    result=[]
    for stamp,irr in zip(stamps,rad):
        if type(stamp) is not int or stamp%3600:
            raise ValueError("Invalid forecast timestamp")
        # stamp is end of preceding averaged hour; only whole future hours.
        if not first<=stamp-3600<first+48*3600:
            continue
        if irr is None:
            continue
        irr=bounded(irr,0,2000)
        kw=min(array["ac_limit_kw"],array["kwp"]*irr/1000*array["performance_ratio"])
        result.append({"start_utc":datetime.fromtimestamp(stamp-3600,timezone.utc).isoformat().replace("+00:00","Z"),
                       "end_utc":datetime.fromtimestamp(stamp,timezone.utc).isoformat().replace("+00:00","Z"),"kw":round(kw,4)})
    if len({r["start_utc"] for r in result})!=len(result):
        raise ValueError("Duplicate forecast timestamps")
    return sorted(result,key=lambda r:r["start_utc"])

def model_weather(payload, now):
    """Separate modeled weather. Missing values stay null, not zero."""
    h = payload.get("hourly", {})
    stamps = h.get("time", [])
    units = payload.get("hourly_units", {})
    if not isinstance(stamps, list) or len(stamps) > 80:
        return []
    first = (int(now)//3600+1)*3600
    if any(type(t) is not int or t % 3600 for t in stamps) or len(set(stamps)) != len(stamps):
        return []
    result = []
    for i, stamp in enumerate(stamps):
        if not first <= stamp-3600 < first+48*3600:
            continue
        item = {"start_utc": datetime.fromtimestamp(stamp-3600,timezone.utc).isoformat().replace("+00:00","Z"),
                "end_utc": datetime.fromtimestamp(stamp,timezone.utc).isoformat().replace("+00:00","Z")}
        for key, (unit, low, high) in WEATHER_FIELDS.items():
            series = h.get(key)
            val = series[i] if units.get(key)==unit and isinstance(series,list) and len(series)==len(stamps) else None
            try:
                item[key] = bounded(val,low,high)
            except (ValueError, TypeError):
                item[key] = None
        result.append(item)
    return sorted(result,key=lambda r:r["start_utc"])

def weather_summary(hours):
    # Totals only with complete coverage of all 48 future hours.
    def values(key):
        return [h[key] for h in hours if h.get(key) is not None]
    def stat(key, operation, complete=False):
        v = values(key)
        return round(operation(v),2) if v and (not complete or len(v)==48) else None
    return {"hours":len(hours),
            "temperature_min_c":stat("temperature_2m",min),
            "temperature_max_c":stat("temperature_2m",max),
            "cloud_mean_pct":stat("cloud_cover",lambda v:sum(v)/len(v)),
            "gust_max_kmh":stat("wind_gusts_10m",max),
            "precipitation_mm":stat("precipitation",sum,True),
            "snowfall_cm":stat("snowfall",sum,True),
            "gti_slot1_kwh_m2":stat("global_tilted_irradiance",lambda v:sum(v)/1000,True),
            "coverage":{key:len(values(key)) for key in WEATHER_FIELDS}}

MET_CACHE = Path("/var/cache/rakurs-weather/met-weather-cache.json")
# Locationforecast rules revised 2026-11-05: minimum 3h outside Nordic region.
# Apply this conservative minimum universally, including failed requests.
MET_MIN_INTERVAL = 3 * 3600

def met_next_request(headers, now):
    minimum = now + MET_MIN_INTERVAL
    try:return max(minimum,parsedate_to_datetime(headers["Expires"]).timestamp())
    except (TypeError,ValueError,KeyError,OverflowError):return minimum

def model_met(payload, now):
    """Map exact one-hour intervals; do not split 6-hour totals or invent GTI."""
    series=payload["properties"]["timeseries"]
    units=payload["properties"]["meta"]["units"]
    if not isinstance(series,list) or len(series)>300:
        raise ValueError("Invalid MET forecast")
    first=(int(now)//3600+1)*3600
    data={}
    for row in series:
        t=datetime.fromisoformat(row["time"].replace("Z","+00:00"))
        if t.tzinfo is None or t.microsecond or t.minute or t.second:
            continue
        stamp=int(t.timestamp())
        if stamp in data:raise ValueError("Duplicate MET timestamp")
        data[stamp]=row["data"]
    def val(obj,key,expected,low,high,factor=1):
        if units.get(key)!=expected:return None
        try:return bounded(obj.get(key),low/factor,high/factor)*factor
        except (ValueError,TypeError):return None
    hours=[]
    for start in range(first,first+48*3600,3600):
        end=start+3600
        instant=data.get(end,{}).get("instant",{}).get("details",{})
        rain=data.get(start,{}).get("next_1_hours",{}).get("details",{})
        if not instant and not rain:continue
        hours.append({"start_utc":datetime.fromtimestamp(start,timezone.utc).isoformat().replace("+00:00","Z"),
                      "end_utc":datetime.fromtimestamp(end,timezone.utc).isoformat().replace("+00:00","Z"),
                      "temperature_2m":val(instant,"air_temperature","celsius",-90,65),
                      "cloud_cover":val(instant,"cloud_area_fraction","%",0,100),
                      "precipitation":val(rain,"precipitation_amount","mm",0,500),
                      "wind_speed_10m":val(instant,"wind_speed","m/s",0,400,3.6),
                      "wind_gusts_10m":val(instant,"wind_speed_of_gust","m/s",0,500,3.6),
                      "snowfall":None,"global_tilted_irradiance":None})
    return hours

def forecast_unavailable(reason, retry_at=None):
    result={"state":"unavailable","arrays":[],"reason_code":reason}
    if isinstance(retry_at,(int,float)) and isfinite(retry_at) and 0<retry_at<4102444800:
        result["retry_at_utc"]=datetime.fromtimestamp(retry_at,timezone.utc).isoformat().replace("+00:00","Z")
    return result

def archive_met(hours, issued_at):
    """Best-effort copy of a fresh MET issue into the forecast archive."""
    import sqlite3
    from . import forecast_archive
    try:
        forecast_archive.record_met(hours, issued_at)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        pass

def met_forecast(config, now):
    """One shared disk cache for Gunicorn workers; honor Expires and 304."""
    lat=trunc(config["latitude"]*10000)/10000
    lon=trunc(config["longitude"]*10000)/10000
    identity=[lat,lon,config["contact"]]
    def store(value):
        with tempfile.NamedTemporaryFile(mode="w",dir=MET_CACHE.parent,delete=False,encoding="utf-8") as stream:
            name=stream.name
            json.dump(value,stream,separators=(",",":"))
        try:os.replace(name,MET_CACHE)
        finally:
            if os.path.exists(name):os.unlink(name)
    with open(str(MET_CACHE)+".lock","a",encoding="utf-8") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        try:
            with MET_CACHE.open(encoding="utf-8") as stream:
                cached=json.loads(stream.read(2_000_001))
            if cached.get("identity")!=identity:cached={}
        except (OSError,ValueError,TypeError):cached={}
        now=time.time()
        if now>=max(cached.get("next",0),cached.get("attempted_at",cached.get("at",0))+MET_MIN_INTERVAL):
            headers={"User-Agent":"RAKURS/1 "+config["contact"],"Accept-Encoding":"gzip"}
            if cached.get("modified"):headers["If-Modified-Since"]=cached["modified"]
            cached.update(identity=identity,attempted_at=now,next=now+MET_MIN_INTERVAL,error=True,reason_code="refresh_interrupted")
            store(cached) # Persist the throttle before the request, even on process death.
            req=Request("https://api.met.no/weatherapi/locationforecast/2.0/complete?"+urlencode({"lat":f"{lat:.4f}","lon":f"{lon:.4f}"}),headers=headers)
            try:
                with build_opener(NoRedirect(),ProxyHandler({})).open(req,timeout=5) as response:
                    raw=response.read(1_000_001)
                    if len(raw)>1_000_000:raise ValueError("MET payload too large")
                    if response.headers.get("Content-Encoding")=="gzip":
                        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:raw=stream.read(2_000_001)
                    if len(raw)>2_000_000:raise ValueError("MET payload too large")
                    payload=json.loads(raw)
                    issued_hours=model_met(payload,now)
                    cached={"identity":identity,"payload":payload,"at":now,"attempted_at":now,"next":met_next_request(response.headers,now),"modified":response.headers.get("Last-Modified"),"error":False}
                    archive_met(issued_hours,now)
            except HTTPError as exc:
                if exc.code==304 and cached.get("payload"):
                    cached.update(next=met_next_request(exc.headers,now),error=False,reason_code=None)
                else:
                    retry=MET_MIN_INTERVAL
                    try:retry=max(retry,int(exc.headers.get("Retry-After","0")))
                    except ValueError:
                        try:retry=max(retry,parsedate_to_datetime(exc.headers["Retry-After"]).timestamp()-now)
                        except (TypeError,ValueError,KeyError,OverflowError):pass
                    cached.update(identity=identity,next=max(now+retry,met_next_request(exc.headers,now)),error=True,reason_code="provider_throttle" if exc.code==429 else "provider_denied" if exc.code in (401,403) else "provider_http_error")
            except OSError:
                cached.update(identity=identity,next=now+MET_MIN_INTERVAL,error=True,reason_code="provider_connection")
            except (ValueError,TypeError,KeyError):
                cached.update(identity=identity,next=now+MET_MIN_INTERVAL,error=True,reason_code="provider_payload")
            store(cached)
        # Never silently present expired weather after a failed refresh.
        if cached.get("error") or not cached.get("payload"):
            reason=cached.get("reason_code")
            if reason not in {"refresh_interrupted","provider_throttle","provider_denied","provider_http_error","provider_connection","provider_payload"}:
                reason="cached_failure"
            return forecast_unavailable(reason,max(cached.get("next",0),cached.get("attempted_at",cached.get("at",0))+MET_MIN_INTERVAL))
        hours=model_met(cached["payload"],now)
        if not hours:return forecast_unavailable("no_future_hours",max(cached.get("next",0),cached.get("attempted_at",cached.get("at",0))+MET_MIN_INTERVAL))
        return {"state":"weather_only","arrays":[],"provider":"MET Norway",
                "updated_at_utc":datetime.fromtimestamp(cached["at"],timezone.utc).isoformat().replace("+00:00","Z"),
                "weather":{"hours":hours,"summary":weather_summary(hours),"kind":"forecast"}}

def forecast():
    try:
        config=load_config()
    except (OSError,ValueError,TypeError,KeyError):
        return {"state":"configuration_error","arrays":[]}
    if config is None:
        return {"state":"not_configured","arrays":[]}
    if config["provider"]=="met_norway":
        try:return met_forecast(config,time.time())
        except OSError:return forecast_unavailable("local_cache_io")
        except (ValueError,TypeError,KeyError):return forecast_unavailable("invalid_cache_or_payload")
    # Do not expose installation coordinates, configuration contents or key.
    identity=json.dumps(config,sort_keys=True)
    now=time.time()
    with _LOCK:
        if _CACHE.get("identity")==identity and now-_CACHE.get("at",0)<TTL:
            return _CACHE["result"]
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                payloads=list(executor.map(lambda a:retrieve(config,a),config["arrays"]))
            arrays=[{"slot":a["slot"],"hours":model_array(p,a,now)} for a,p in zip(config["arrays"],payloads)]
            weather=model_weather(payloads[0],now)
            common=set.intersection(*[{r["start_utc"] for r in a["hours"]} for a in arrays])
            result={"state":"available" if common else "unavailable","arrays":arrays,"common_hours":len(common),
                    "weather":{"hours":weather,"summary":weather_summary(weather),"kind":"forecast","gti_slot":1},
                    "estimated_kwh":round(sum(r["kw"] for a in arrays for r in a["hours"] if r["start_utc"] in common),2) if common else None,
                    "updated_at_utc":datetime.fromtimestamp(now,timezone.utc).isoformat().replace("+00:00","Z"),
                    "provider":"Open-Meteo","method":"GTI × installed DC kWp × configured performance ratio; per-inverter AC cap"}
        except Exception:
            # Never expose remote errors containing URL, API key or coordinates.
            result={"state":"unavailable","arrays":[]}
        _CACHE.update(identity=identity,at=now,result=result)
        return result
