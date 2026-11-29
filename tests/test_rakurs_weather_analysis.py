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
