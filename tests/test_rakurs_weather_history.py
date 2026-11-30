"""NASA POWER offline contracts, local calendar, coverage, no fabricated samples."""
import importlib.util
from datetime import date
from pathlib import Path
spec=importlib.util.spec_from_file_location("weather_history",Path(__file__).resolve().parents[1]/"deploy/rakurs/standalone/weather_history.py")
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
assert len(m.bounds(date(2025,3,30),"day"))==23
assert len(m.bounds(date(2025,10,26),"day"))==25
assert len(m.bounds(date(2025,2,1),"month"))==28
assert len(m.bounds(date(2025,1,1),"year"))==12
payload={"header":{"time_standard":"UTC","fill_value":-999},"parameters":{},"properties":{"parameter":{}}}
for key,(_,units,_,_) in m.FIELDS.items():
    payload["parameters"][key]={"units":units[0]}
    payload["properties"]["parameter"][key]={"2025010100":0,"2025010101":-999}
rows=m.normalize(payload,date(2025,1,1),date(2025,1,1))
assert len(rows)==1 and rows[0][1:]==(0,)*len(m.COLS)
data=[dict(zip(m.COLS,rows[0][1:]))]
assert m.summarize(data,1)["ghi_wh_m2"]==0
assert m.summarize(data,2)["ghi_wh_m2"] is None
assert m.summarize(data,2)["coverage"]["ghi_wh_m2"]==1
payload["header"]["time_standard"]="LST"
try:m.normalize(payload,date(2025,1,1),date(2025,1,1))
except ValueError:pass
else:raise AssertionError("LST not allowed")
assert m.report(date(2025,1,1),"day",Path("/nonexistent/rakurs-weather-test"))["state"]=="not_imported"
print("RAKURS_NASA_UTC_DST_COVERAGE_ZERO=PASS")
