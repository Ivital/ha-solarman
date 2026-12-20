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

# V61 independent PV forecast: no fabricated capacity, exact hourly alignment,
# south-zero conversion, null coverage, common-hour totals and shared throttle.
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import pv_forecast as pv
from unittest.mock import Mock
site={"latitude":47.9,"longitude":33.3}
base={"enabled":True,"provider":"open_meteo_noncommercial","terms_accepted":True,
      "external_location_sharing_approved":True,"noncommercial_use_confirmed":True,
      "arrays":[{"slot":1,"tilt":60,"azimuth":220,"performance_ratio":.8},
                {"slot":2,"tilt":30,"azimuth":90,"performance_ratio":.8,"kwp":10,"ac_limit_kw":2}]}
config=pv.validate(base,site)
try:pv.validate(dict(base,noncommercial_use_confirmed=False),site)
except ValueError:pass
else:raise AssertionError("unapproved free API")
def sample(now):
    first=(int(now)//3600+1)*3600
    return {"hourly":{"time":[first+3600,first+7200,first+10800],"global_tilted_irradiance":[500,0,None]},
            "hourly_units":{"global_tilted_irradiance":"W/m²"}}
now=1800000000
p=sample(now)
r=pv.model([p,p],config,now)
assert r["common_hours"]==2 and not r["complete"] and r["estimated_kwh"] is None
assert r["arrays"][0]["hours"][0]["kw"] is None and r["arrays"][0]["specific_kwh_kwp"]==.4
assert r["arrays"][1]["hours"][0]["kw"]==2 and r["arrays"][1]["hours"][1]["kw"]==0
assert r["arrays"][1]["hours"][2]["kw"] is None
assert len(r["arrays"][0]["hours"])==48
with tempfile.TemporaryDirectory() as folder:
    path=Path(folder)/"pv.json"
    fetch=Mock(return_value=p)
    with patch.object(pv.time,"time",return_value=now):
        r=pv.cached_forecast(config,now,path,fetch)
        assert fetch.call_count==2
        assert [x.args[1]["azimuth"] for x in fetch.call_args_list]==[40,-90]
        assert pv.cached_forecast(config,now,path,fetch)==r and fetch.call_count==2
        changed={**config,"arrays":[dict(config["arrays"][0],tilt=40),config["arrays"][1]]}
        assert pv.cached_forecast(changed,now,path,fetch)["reason_code"]=="configuration_changed"
        assert fetch.call_count==2
    assert "latitude" not in path.read_text() and "api_key" not in path.read_text()
with patch.object(pv,"load_config",return_value=None),patch.object(pv.weather,"retrieve") as remote:
    assert pv.forecast()["state"]=="not_configured"
    remote.assert_not_called()
print("RAKURS_V61_INDEPENDENT_PV_FORECAST_COVERAGE_AND_THROTTLE=PASS")

# V62: planning uses a recent, identity-matched forecast without network or writes.
with tempfile.TemporaryDirectory() as folder:
    path=Path(folder)/"pv.json"
    fetch=Mock(return_value=p)
    with patch.object(pv.time,"time",return_value=now):
        pv.cached_forecast(config,now,path,fetch)
    saved=path.read_bytes()
    with patch.object(pv,"load_config",return_value=config),patch.object(pv.weather,"retrieve") as remote:
        assert pv.peek_forecast(now,path)["state"]=="available"
        assert pv.peek_forecast(now+21601,path)["state"]=="stale_or_unavailable"
        assert pv.peek_forecast(now-1,path)["state"]=="stale_or_unavailable"
        remote.assert_not_called()
    assert path.read_bytes()==saved
    with patch.object(pv,"load_config",return_value={**config,"arrays":[dict(config["arrays"][0],tilt=45),config["arrays"][1]]}):
        assert pv.peek_forecast(now,path)["state"]=="stale_or_unavailable"
print("RAKURS_V62_PV_CACHE_READ_ONLY=PASS")

# V68: prospective receipts, zero forecasts, lead time, retention and read-only history.
with tempfile.TemporaryDirectory() as folder:
    path=Path(folder)/"pv.json"
    start=(now//3600+4)*3600
    issued=now
    snapshot={"issued_at":issued,"rows":[[1,start,0],[2,start,2],[1,start-7200,9]]}
    later={"issued_at":start-3600,"rows":[[1,start,99]]}
    old={"issued_at":now-8*86400,"rows":[[1,start,100]]}
    selected=pv.select_history([old,snapshot,later],start+3600)
    assert selected[(1,start)]["forecast_kwh"]==0
    assert selected[(2,start)]["forecast_kwh"]==2
    assert (1,start-7200) not in selected
    assert pv.select_history([snapshot],start)=={}
    import hashlib,json
    identity=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
    pv.save(path,{"identity":identity,"history":[snapshot],"error":"provider_connection"})
    saved=path.read_bytes()
    with patch.object(pv,"load_config",return_value=config),patch.object(pv.weather,"retrieve") as remote:
        state,rows=pv.read_forecast_history(start+3600,path)
        assert state=="available" and rows==selected
        remote.assert_not_called()
    assert path.read_bytes()==saved
    pv.save(path,{"identity":identity,"payloads":[p,p],"at":now})
    with patch.object(pv,"load_config",return_value=config):
        assert pv.read_forecast_history(start+3600,path)==("no_completed_forecasts",{})
print("RAKURS_V68_FORECAST_HISTORY_CAUSAL_READ_ONLY=PASS")

# V69: distinguish missing history, future coverage and unavailable capacity
# without retrieving weather or mutating the cache.
with tempfile.TemporaryDirectory() as folder:
    path=Path(folder)/"pv.json"
    start=(now//3600+4)*3600
    identity=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
    pv.save(path,{"identity":identity,"history":[{"issued_at":now,"rows":[[1,start,0],[2,start,2],[1,start+3600,1],[2,start+3600,2]]}],"at":now,"next":now+10800})
    saved=path.read_bytes()
    with patch.object(pv,"load_config",return_value=config),patch.object(pv.weather,"retrieve") as remote:
        state,records,diag=pv.forecast_history_details(start+3600,path)
        assert state=="available" and len(records)==2
        assert diag["snapshot_count"]==1 and diag["last_issued_at_utc"]==pv.iso(now)
        assert all(x["stored_hours"]==2 and x["completed_hours"]==1 and x["future_hours"]==1 for x in diag["slots"])
        assert "identity" not in diag and "api_key" not in diag
        assert pv.forecast_history_details(now,path)[0]=="no_completed_forecasts"
        assert pv.forecast_history_details(now,path.with_name("missing.json"))[0]=="no_history"
        remote.assert_not_called()
    assert path.read_bytes()==saved
    with patch.object(pv,"load_config",return_value=None):
        assert pv.forecast_history_details(now,path)[0]=="not_configured"
    with patch.object(pv,"load_config",side_effect=PermissionError):
        assert pv.forecast_history_details(now,path)[0]=="configuration_error"
print("RAKURS_V69_FORECAST_HISTORY_DIAGNOSTICS_READ_ONLY=PASS")

# V70: explicit provisioning does not fabricate DC, geometry or terms.
profile=pv.pv_profile.default_profile()
approved={"enabled":True,"provider":"open_meteo_noncommercial","terms_accepted":True,
          "external_location_sharing_approved":True,"noncommercial_use_confirmed":True}
for a in profile["arrays"]:
    a["tilt"]=51
    a["kwp"]=10
    a["confirmed"]=["tilt","azimuth","kwp"]
with patch.object(pv.weather,"retrieve") as remote:
    value=pv.provisioned_config(approved,profile,site)
    assert value["arrays"][0]["kwp"]==10 and "confirmed" not in value["arrays"][0]
    assert pv.provisioned_config({"enabled":False},None,None)=={"enabled":False}
    for raw,prof,loc in [(approved,pv.pv_profile.default_profile(),site),
                         (dict(approved,terms_accepted=False),profile,site),
                         (dict(approved,external_location_sharing_approved=False),profile,site),
                         (dict(approved,api_key="unexpected"),profile,site),
                         (approved,profile,None)]:
        try:pv.provisioned_config(raw,prof,loc)
        except ValueError:pass
        else:raise AssertionError("unsafe forecast configuration")
    with patch.object(pv,"load_config",return_value=None),patch.object(pv.pv_profile,"load",return_value=profile),patch.object(pv.weather,"load_config",return_value=site):
        details=pv.forecast_readiness()
        assert details["ready_to_configure"] and details["forecast_state"]=="not_configured"
        assert "latitude" not in details and "api_key" not in details
        assert pv.forecast()["readiness"]==details
    remote.assert_not_called()
print("RAKURS_V70_FORECAST_PROVISIONING_EXPLICIT_LOCAL_ONLY=PASS")

# V77: timer refuses unconfirmed geometry or capacity; check never fetches.
with patch.object(pv,"cached_forecast") as fetch,patch.object(pv,"load_config",return_value=None):
    assert pv.scheduled_refresh()=={"state":"not_configured"}
    fetch.assert_not_called()
config=pv.validate(value,site)
with patch.object(pv,"cached_forecast") as fetch,patch.object(pv,"load_config",return_value=config):
    with patch.object(pv.pv_profile,"load",return_value=pv.pv_profile.default_profile()):
        assert pv.scheduled_refresh()=={"state":"profile_not_confirmed"}
        fetch.assert_not_called()
    with patch.object(pv.pv_profile,"load",return_value=profile):
        assert pv.scheduled_refresh(check=True)=={"state":"ready"}
        fetch.assert_not_called()
        fetch.return_value={"state":"available","common_hours":48,"api_key":"never print"}
        assert pv.scheduled_refresh()=={"state":"available","reason_code":None,"common_hours":48}
        fetch.assert_called_once()
        fetch.return_value={"state":"unavailable","reason_code":"provider_throttle"}
        assert pv.scheduled_refresh()["reason_code"]=="provider_throttle"
        fetch.side_effect=OSError("sensitive")
        assert pv.scheduled_refresh()=={"state":"configuration_or_cache_error"}
print("RAKURS_V77_PV_SCHEDULED_REFRESH_GATE=PASS")

# V77: 30 days of bounded prospective releases, exact disjoint horizon edges.
start=1800000000
snapshots=[{"issued_at":start-h*3600,"rows":[[1,start,h]]} for h in (3,6,12,24,48,49)]
assert pv.select_history(snapshots,start+3600)[(1,start)]["forecast_kwh"]==3
for band,expected in (("3-6",3),("6-12",6),("12-24",12),("24-48",24)):
    assert pv.select_history(snapshots,start+3600,band)[(1,start)]["forecast_kwh"]==expected
assert pv.select_history([snapshots[-2]],start+3600,"24-48")[(1,start)]["forecast_kwh"]==48
assert pv.select_history([snapshots[-1]],start+3600)=={}
assert len(pv.history_at([{"issued_at":start-29*86400,"rows":[]},{"issued_at":start-31*86400,"rows":[]}],start))==1
assert pv.HISTORY_LIMIT==256 and pv.HISTORY_SECONDS==30*86400
# Worst-size representative history under the single shared file cap.
history=[{"issued_at":start-i*10800,"rows":[[slot,start+j*3600,999.123456] for slot in (1,2) for j in range(48)]} for i in range(256)]
assert len(json.dumps({"history":history},separators=(",",":")).encode())<pv.MAX_CACHE_BYTES
print("RAKURS_V77_FORECAST_RETENTION_AND_LEAD_BANDS=PASS")



import unittest





class WeatherAnalysisTests(unittest.TestCase):

    def test_default_profile_geometry_and_retention(self):

        defaults = pv.pv_profile.default_profile()

        self.assertEqual(

            [(a["slot"], a["tilt"], a["azimuth"]) for a in defaults["arrays"]],

            [(1, 51.0, 198.0), (2, 95.0, 108.0)],

        )

        self.assertEqual(pv.HISTORY_LIMIT, 256)

        self.assertEqual(pv.HISTORY_SECONDS, 30 * 86400)





if __name__ == "__main__":

    unittest.main()

