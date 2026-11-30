"""Offline validation of hourly meteorology; never call the provider."""
import importlib.util
from pathlib import Path

spec=importlib.util.spec_from_file_location("solar",Path(__file__).resolve().parents[1]/"deploy/rakurs/standalone/solar_forecast.py")
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
now=0
stamps=[(i+2)*3600 for i in range(48)]
payload={"hourly":{"time":stamps},"hourly_units":{}}
for key,(unit,lo,hi) in m.WEATHER_FIELDS.items():
    payload["hourly"][key]=[1]*48
    payload["hourly_units"][key]=unit
rows=m.model_weather(payload,now)
assert len(rows)==48 and rows[0]["start_utc"]=="1970-01-01T01:00:00Z"
summary=m.weather_summary(rows)
assert summary["precipitation_mm"]==48
assert summary["gti_slot1_kwh_m2"]==0.05
payload["hourly"]["precipitation"][0]=None
payload["hourly_units"]["cloud_cover"]="fraction"
summary=m.weather_summary(m.model_weather(payload,now))
assert summary["precipitation_mm"] is None and summary["coverage"]["precipitation"]==47
assert summary["cloud_mean_pct"] is None
assert m.weather_summary([])["temperature_min_c"] is None
print("RAKURS_WEATHER_FORECAST_COVERAGE_AND_UNITS=PASS")

# MET Norway weather-only path never requires DC capacity or a guessed irradiance.
cfg={"enabled":True,"provider":"met_norway","external_location_sharing_approved":True,
     "terms_accepted":True,"contact":"https://example.org/contact","latitude":47.9,"longitude":33.3}
assert m.validate(cfg)["arrays"]==[]
try:m.validate(dict(cfg,terms_accepted=False))
except ValueError:pass
else:raise AssertionError("MET terms acceptance required")
payload={"properties":{"meta":{"units":{"air_temperature":"celsius","cloud_area_fraction":"%","wind_speed":"m/s","precipitation_amount":"mm"}},"timeseries":[
    {"time":"1970-01-01T01:00:00Z","data":{"next_1_hours":{"details":{"precipitation_amount":2}}}},
    {"time":"1970-01-01T02:00:00Z","data":{"instant":{"details":{"air_temperature":-1,"cloud_area_fraction":80,"wind_speed":5}},"next_6_hours":{"details":{"precipitation_amount":12}}}}
]}}
rows=m.model_met(payload,0)
assert len(rows)==1 and rows[0]["precipitation"]==2 and rows[0]["wind_speed_10m"]==18
assert rows[0]["global_tilted_irradiance"] is None and rows[0]["snowfall"] is None
assert m.weather_summary(rows)["precipitation_mm"] is None
print("RAKURS_MET_WEATHER_ONLY_NO_FABRICATED_IRRADIANCE=PASS")

# Locationforecast global caching rules effective 2026-11-05.
assert m.MET_MIN_INTERVAL==10800
assert m.met_next_request({},0)==10800
assert m.met_next_request({"Expires":"Thu, 01 Jan 1970 01:00:00 GMT"},0)==10800
assert m.met_next_request({"Expires":"Thu, 01 Jan 1970 04:00:00 GMT"},0)==14400
print("RAKURS_MET_MINIMUM_THREE_HOUR_CACHE=PASS")

# V59: safe diagnostic categories without provider URL, credentials or coordinates.
from unittest.mock import patch
from urllib.error import HTTPError
import tempfile
import json
with tempfile.TemporaryDirectory() as tmp:
    cache=Path(tmp)/"met.json"
    config=m.validate(cfg)
    stamp=1800000000
    with patch.object(m,"MET_CACHE",cache),patch.object(m.time,"time",return_value=stamp),patch.object(m,"build_opener") as opener:
        opener.return_value.open.side_effect=HTTPError("https://secret.invalid/path",429,"secret",{"Retry-After":"14400"},None)
        failed=m.met_forecast(config,stamp)
        assert failed["reason_code"]=="provider_throttle" and "retry_at_utc" in failed
        assert "secret" not in json.dumps(failed)
        assert m.met_forecast(config,stamp)==failed
        assert opener.return_value.open.call_count==1
    with patch.object(m,"load_config",return_value=config),patch.object(m,"met_forecast",side_effect=PermissionError("secret path")):
        assert m.forecast()=={"state":"unavailable","arrays":[],"reason_code":"local_cache_io"}
print("RAKURS_V59_FORECAST_SAFE_DIAGNOSTICS_AND_THROTTLE=PASS")

# V59: only a dedicated cache directory may be writable in the web service.
assert m.MET_CACHE == Path("/var/cache/rakurs-weather/met-weather-cache.json")
root=Path(__file__).resolve().parents[1]/"deploy/rakurs/standalone"
unit=(root/"rakurs-standalone.service").read_text()
dropin=(root/"weather-cache.conf").read_text()
assert "ProtectSystem=strict" in unit and "CacheDirectory=rakurs-weather" in unit
assert dropin=="[Service]\nCacheDirectory=rakurs-weather\nCacheDirectoryMode=0750\n"
assert "ReadWritePaths=/var/lib/rakurs" not in unit+dropin
print("RAKURS_V59_MET_DEDICATED_CACHE_SANDBOX=PASS")
