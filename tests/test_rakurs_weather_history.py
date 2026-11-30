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

# Exercise SQLite aggregation against an actual temporary database, without network.
import sqlite3
import tempfile
from unittest.mock import patch
with tempfile.TemporaryDirectory() as directory:
    path=Path(directory)/"archive.sqlite3"
    con=sqlite3.connect(path)
    con.execute("CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT)")
    con.execute("INSERT INTO metadata VALUES('imported_at_utc','2025-02-01T00:00:00Z')")
    con.execute("CREATE TABLE weather(stamp INTEGER PRIMARY KEY,"+",".join(c+" REAL" for c in m.COLS)+")")
    lo=m.midnight(date(2025,1,1))
    con.executemany("INSERT INTO weather VALUES("+",".join("?" for _ in range(1+len(m.COLS)))+")",[(lo+i*3600,1,50,2,0,100,200) for i in range(24)])
    con.commit()
    con.close()
    # CI is unprivileged; override only permission gate, preserve SQLite read-only mode.
    with patch.object(m,"connect_read",side_effect=lambda p:sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True)):
        data=m.report(date(2025,1,1),"day",path)
        assert data["summary"]["ghi_wh_m2"]==2400 and data["summary"]["precipitation_mm"]==0
        assert data["summary"]["temperature_c"]==1 and len(data["buckets"])==24
        month=m.report(date(2025,1,1),"month",path)
        assert month["summary"]["ghi_wh_m2"] is None and month["buckets"][0]["ghi_wh_m2"]==2400
        assert month["buckets"][1]["ghi_wh_m2"] is None
print("RAKURS_NASA_SQLITE_PERIOD_AGGREGATION=PASS")
