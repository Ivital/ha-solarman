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
# Provider fill, absent, null and invalid are distinct without changing values.
from copy import deepcopy
diagnostic_payload=deepcopy(payload)
ghi=diagnostic_payload["properties"]["parameter"]["ALLSKY_SFC_SW_DWN"]
ghi.update({"2025010102":None,"2025010103":True,"2025010104":2500,"2025010105":"0"})
counts={}
assert m.normalize(diagnostic_payload,date(2025,1,1),date(2025,1,1),diagnostics=counts)==rows
assert counts["ghi_wh_m2"]=={"valid":1,"fill":1,"null":1,"invalid":3,"absent":18}
assert all(sum(c.values())==24 for c in counts.values())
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
# Exact expected horizon, leading/trailing gaps, NULL and valid zero.
from datetime import timedelta
with sqlite3.connect(":memory:") as con:
    con.execute("CREATE TABLE weather(stamp INTEGER PRIMARY KEY,"+",".join(c+" REAL" for c in m.COLS)+")")
    first=date(2025,1,1)
    base=m.utc_day_start(first)
    records=[(base+i*3600,0,0,0,0,None,None) for i in range(32*24)]
    records.append((base+32*86400+1,0,0,0,0,0,0)) # invalid off-hour row
    con.executemany("INSERT INTO weather VALUES("+",".join("?" for _ in range(1+len(m.COLS)))+")",records)
    plan=m.repair_plan(con,first-timedelta(days=1),first+timedelta(days=32))
    assert len(plan)==4,plan
    assert plan[0]["missing"]["rows"]==24
    assert plan[1]["start"]=="2025-01-01" and plan[1]["end"]=="2025-01-31"
    assert plan[1]["missing"]=={"ghi_wh_m2":744,"clear_wh_m2":744}
    assert plan[2]["missing"]=={"ghi_wh_m2":24,"clear_wh_m2":24}
    assert plan[3]["missing"]["rows"]==24
print("RAKURS_V77_NASA_REPAIR_PLAN=PASS")

# Regression: a valid first chunk survives transport failure; missing solar
# does not discard weather; retry skips complete chunks and preserves GHI.
from datetime import timedelta
from types import SimpleNamespace
import os
with tempfile.TemporaryDirectory() as directory:
    path=Path(directory)/"weather.sqlite3"
    cfg={"latitude":1.0,"longitude":2.0}
    first=date(2025,1,1)
    last=date(2025,2,2)
    def fake_fetch(config,start,end):
        lo=m.utc_day_start(start)
        hi=m.utc_day_start(end+timedelta(days=1))
        return [(stamp,1,50,2,0,100,200) for stamp in range(lo,hi,3600)]
    def ro(p):return sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True)
    with patch.object(m,"connect_read",side_effect=ro), patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())), patch.object(m.os,"chown"), patch.object(m.time,"sleep"):
        with patch.object(m,"fetch",side_effect=[fake_fetch(cfg,first-timedelta(days=1),date(2025,1,30)),OSError("transport interrupted")]):
            try:m.import_archive(cfg,first,last,path)
            except OSError:pass
            else:raise AssertionError("transport error expected")
        assert path.exists()
        con=ro(path)
        assert con.execute("SELECT count(*) FROM weather").fetchone()[0]==744
        con.close()
        def missing_solar(config,start,end):
            return [(*r[:-2],None,None) for r in fake_fetch(config,start,end)]
        with patch.object(m,"fetch",side_effect=missing_solar) as remote:
            assert m.import_archive(cfg,first,last,path)==1
            assert remote.call_count==1
        con=ro(path)
        assert con.execute("SELECT count(*),count(ghi_wh_m2),count(temperature_c) FROM weather").fetchone()==(816,744,816)
        con.close()
        # Null in later payload never erases an already published numeric value.
        m.publish_chunk(cfg,[(m.utc_day_start(first),None,60,None,None,None,None)],path,os.getgid())
        con=ro(path)
        assert con.execute("SELECT temperature_c,humidity_pct,ghi_wh_m2 FROM weather WHERE stamp=?",(m.utc_day_start(first),)).fetchone()==(1,60,100)
        con.close()
        with patch.object(m,"fetch",side_effect=fake_fetch) as remote:
            assert m.import_archive(cfg,first,last,path)==0
            assert remote.call_count==1
        with patch.object(m,"fetch") as remote:
            assert m.import_archive(cfg,first,last,path)==0
            remote.assert_not_called()
        assert m.report(date(2025,2,1),"day",path)["summary"]["ghi_wh_m2"]==2400
print("RAKURS_NASA_RESUME_PARTIAL_ATOMIC_NON_NULL=PASS")

# Partial calendar values are explicit, never extrapolated. Solar comparison
# uses only the intersection, including genuine zero nighttime observations.
def sample(ghi,clear,temp=1):
    return {"ghi_wh_m2":ghi,"clear_wh_m2":clear,"temperature_c":temp,
            "humidity_pct":50,"wind_ms":2,"precipitation_mm":0}
s=m.summarize([sample(100,200),sample(100,None),sample(None,500),sample(0,0)],5)
assert s["ghi_wh_m2"] is None and s["available_values"]["ghi_wh_m2"]==200
assert s["available_values"]["clear_wh_m2"]==700
assert s["matched_solar"]=={"hours":2,"ghi_wh_m2":100,"clear_wh_m2":200,"ratio_pct":50}
assert m.summarize([sample(0,0)],1)["matched_solar"]["ratio_pct"] is None
assert m.summarize([],24)["available_values"]["temperature_c"] is None
assert m.summarize([sample(250,200)],1)["matched_solar"]["ratio_pct"]==125
print("RAKURS_NASA_PARTIAL_PERIOD_AND_MATCHED_SOLAR=PASS")

# V59: bounded rolling windows and opt-in timer contracts.
assert m.rolling_start(date(2026,11,22),35)==date(2026,10,19)
assert m.rolling_start(date(2026,11,22),180)==date(2026,5,27)
assert m.rolling_start(date(2025,1,2),35)==m.FIRST
for invalid in (0,367,True):
    try:m.rolling_start(date(2026,11,22),invalid)
    except ValueError:pass
    else:raise AssertionError("Invalid automatic repair window")
root=Path(__file__).resolve().parents[1]/"deploy/rakurs/standalone"
service=(root/"rakurs-nasa-refresh@.service").read_text()
assert "/usr/bin/python3 -I -B" in service
assert "ProtectSystem=strict" in service and "ReadWritePaths=/etc/rakurs" in service
assert "--apply --approve-location-sharing --rolling-days %i" in service
for name,days in (("daily",35),("weekly",180)):
    timer=(root/f"rakurs-nasa-{name}.timer").read_text()
    assert f"Unit=rakurs-nasa-refresh@{days}.service" in timer and "Persistent=true" in timer
import subprocess
p=subprocess.run(["bash",str(root/"install_nasa_timers.sh"),"--check"],capture_output=True,text=True,check=True)
assert "NASA_TIMER_PREFLIGHT=PASS" in p.stdout
print("RAKURS_V59_NASA_ROLLING_WINDOWS_AND_OPT_IN_TIMERS=PASS")

# V61 local source diagnostics, independent of the network.
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import weather_status as status
from datetime import datetime
with tempfile.TemporaryDirectory() as folder:
    p=Path(folder)/"weather.sqlite3"
    con=sqlite3.connect(p)
    con.execute("CREATE TABLE weather(stamp INTEGER PRIMARY KEY,"+",".join(c+" REAL" for c in m.COLS)+")")
    lo=m.utc_day_start(date(2025,1,1))
    con.executemany("INSERT INTO weather VALUES("+",".join("?" for _ in range(7))+")",[(lo,1,50,2,0,100,200),(lo+7200,1,50,2,0,None,None)])
    con.commit();con.close()
    with patch.object(m,"connect_read",side_effect=lambda p: (p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(status.nasa,"connect_read",side_effect=lambda p:(p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(status.met,"load_config",return_value=None),patch.object(status.met,"forecast",side_effect=AssertionError("network not allowed")):
        r=status.report(datetime(2025,1,9,tzinfo=m.UTC),p,Path(folder)/"absent")
        assert r["nasa"]["state"]=="partial" and r["nasa"]["missing_hours"]==1
        fields={f["field"]:f for f in r["nasa"]["fields"]}
        assert fields["ghi_wh_m2"]["missing"]==2 and fields["temperature_c"]["available"]==2
        assert r["nasa"]["days"][-1]["fields"]["ghi_wh_m2"]==1
        assert r["cams"]["state"]=="not_imported" and r["met"]["state"]=="not_configured"
        target=date(2025,1,1)
        assert status.archive_status(p,"weather",m.COLS,target)==status.archive_status(p,"weather",m.COLS,target,legacy=True)
        assert status.archive_status(p,"weather",m.COLS,target+timedelta(days=1))==status.archive_status(p,"weather",m.COLS,target+timedelta(days=1),legacy=True)
print("RAKURS_WEATHER_SOURCE_LOCAL_COVERAGE=PASS")

# V76: scalar aggregates are tied to the exact atomic archive generation.
# Fresh target dates, NULL, holes and all three CAMS reliability levels
# retain the old report contract. No provider calls or writes by the reader.
from standalone import solar_resource as cams
with tempfile.TemporaryDirectory() as folder:
    directory=Path(folder)
    p=directory/"solar.sqlite3"
    def publish_fixture(path,records):
        tmp=directory/"next.sqlite3"
        with sqlite3.connect(tmp) as con:
            con.execute("CREATE TABLE solar(stamp INTEGER PRIMARY KEY,"+",".join(c+" REAL NOT NULL" for c in cams.COLS)+")")
            con.executemany("INSERT INTO solar VALUES("+",".join("?" for _ in range(1+len(cams.COLS)))+")",records)
        con.close()
        os.replace(tmp,path)
    first=m.utc_day_start(date(2025,1,1))
    records=[(first,*([0]*9),0),(first+3600,*([1]*9),.5),(first+7200,*([2]*9),1)]
    publish_fixture(p,records)
    target=date(2025,1,1)
    queries=[]
    def ro(path):
        path.stat()
        con=sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True)
        con.set_trace_callback(queries.append)
        return con
    with patch.object(status.nasa,"connect_read",side_effect=ro):
        baseline=status.archive_status(p,"solar",cams.COLS,target,legacy=True)
        queries.clear()
        cold=status.archive_status(p,"solar",cams.COLS,target)
        assert cold==baseline
        assert cold["reliability"]=={"usable_hours":2,"below_one_hours":2,"zero_hours":1}
        assert len(queries)==2,queries
        queries.clear()
        assert status.archive_status(p,"solar",cams.COLS,target)==baseline
        assert len(queries)==1,queries
        tomorrow=target+timedelta(days=1)
        assert status.archive_status(p,"solar",cams.COLS,tomorrow)==status.archive_status(p,"solar",cams.COLS,tomorrow,legacy=True)
        assert status.archive_status(p,"solar",cams.COLS,tomorrow)["target_utc"]!=baseline["target_utc"]
        publish_fixture(p,records+[(first+10800,*([3]*9),1)])
        queries.clear()
        changed=status.archive_status(p,"solar",cams.COLS,target)
        assert len(queries)==2 and changed["rows"]==4
        assert changed==status.archive_status(p,"solar",cams.COLS,target,legacy=True)
        # Simulate a publication between the initial stat and opening the
        # image. The reader must not associate the new file with an old key.
        original=ro
        def replace_before_open(path):
            publish_fixture(path,records)
            return original(path)
        with patch.object(status.nasa,"connect_read",side_effect=replace_before_open):
            race=status.archive_status(p,"solar",cams.COLS,target)
        assert race["rows"]==3 and race==status.archive_status(p,"solar",cams.COLS,target,legacy=True)
        # A denied open must never return cached data.
        with patch.object(status.nasa,"connect_read",side_effect=ValueError("permission")):
            assert status.archive_status(p,"solar",cams.COLS,target)["state"]=="unavailable"
        publish_fixture(p,[])
        assert status.archive_status(p,"solar",cams.COLS,target)==status.archive_status(p,"solar",cams.COLS,target,legacy=True)
        assert status.archive_status(p,"solar",cams.COLS,target)["state"]=="no_data"
        p.unlink()
        assert status.archive_status(p,"solar",cams.COLS,target)["state"]=="not_imported"
print("RAKURS_V76_WEATHER_ARCHIVE_GENERATION_PARITY=PASS")

# Import receipts: partial is not failure, expired running state is detectable,
# no provider credentials or exception strings are serialized.
import json
from standalone import weather_run as wr
from datetime import timezone,timedelta
from types import SimpleNamespace
with tempfile.TemporaryDirectory() as folder:
    directory=Path(folder)
    with patch.object(wr.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=0)),patch.object(wr.os,"fchown"):
        with wr.track("nasa_daily",directory) as outcome:
            assert json.loads(wr.path_for("nasa_daily",directory).read_text())["state"]=="running"
            outcome["state"]="partial"
        assert json.loads(wr.path_for("nasa_daily",directory).read_text())["state"]=="partial"
        try:
            with wr.track("cams_daily",directory):
                raise RuntimeError("secret must not appear")
        except RuntimeError:pass
        assert "secret" not in wr.path_for("cams_daily",directory).read_text()
        assert json.loads(wr.path_for("cams_daily",directory).read_text())["state"]=="failed"
        assert not wr.path_for("nasa_weekly",directory).exists()
        now=datetime.now(timezone.utc)
        wr.write_receipt("nasa_weekly",{"state":"running","started_at_utc":(now-timedelta(minutes=21)).isoformat()},directory)
        original_fstat=wr.os.fstat
        def root_stat(fd):
            st=original_fstat(fd)
            return SimpleNamespace(st_uid=0,st_mode=st.st_mode,st_size=st.st_size)
        with patch.object(wr.os,"fstat",side_effect=root_stat):
            assert wr.read_receipt("nasa_daily",now,directory)["state"]=="partial"
            assert wr.read_receipt("cams_daily",now,directory)["state"]=="failed"
            assert wr.read_receipt("nasa_weekly",now,directory)["state"]=="interrupted"
            assert wr.read_receipt("nasa_daily",now+timedelta(days=2),directory)["overdue"]
print("RAKURS_WEATHER_RUN_RECEIPTS=PASS")

import unittest

class RecentMeteorologyTests(unittest.TestCase):
    def test_separate_lag_and_atomic_merge(self):
        # Recent NASA meteorology uses a distinct bounded field set and never overwrites solar with null.
        met_payload={"header":{"time_standard":"UTC","fill_value":-999},"parameters":{},"properties":{"parameter":{}}}
        for key in m.MET_FIELDS:
            met_payload["parameters"][key]={"units":m.FIELDS[key][1][0]}
            met_payload["properties"]["parameter"][key]={"2026120500":0,"2026120501":-999}
        met_counts={}
        assert m.normalize(met_payload,date(2026,12,5),date(2026,12,5),diagnostics=met_counts,fields=m.MET_FIELDS)==[(m.utc_day_start(date(2026,12,5)),0,0,0,0,None,None)]
        assert set(met_counts)==set(m.MET_COLS)
        try:m.normalize(met_payload,date(2026,12,5),date(2026,12,5))
        except ValueError:pass
        else:raise AssertionError("Full response must contain solar fields")
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/"weather.sqlite3"
            cfg={"latitude":1.0,"longitude":2.0}
            today=date(2026,12,12)
            stamp=m.utc_day_start(date(2026,12,5))
            def ro(p):return sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True)
            def met_fetch(config,start,end,*,fields):
                assert fields==m.MET_FIELDS
                assert (start,end)==(date(2026,12,5),date(2026,12,9))
                return [(s,2,50,3,0,None,None) for s in range(stamp,m.utc_day_start(end+timedelta(days=1)),3600)]
            with patch.object(m,"connect_read",side_effect=ro),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"):
                m.publish_chunk(cfg,[(stamp,1,50,2,0,100,200)],p,os.getgid())
                with patch.object(m,"fetch",side_effect=met_fetch) as fetch:
                    result=m.recent_meteorology(cfg,today,p)
                    assert result["expected_hours"]==120 and result["state"]=="complete"
                    assert fetch.call_count==1
                    assert m.recent_meteorology(cfg,today,p)["state"]=="complete"
                    assert fetch.call_count==1
                with ro(p) as con:
                    assert con.execute("SELECT temperature_c,ghi_wh_m2,clear_wh_m2 FROM weather WHERE stamp=?",(stamp,)).fetchone()==(2,100,200)
                    assert con.execute("SELECT count(temperature_c),count(ghi_wh_m2) FROM weather").fetchone()==(120,1)
        print("RAKURS_NASA_RECENT_METEOROLOGY_SEPARATE_LAG=PASS")

if __name__ == "__main__":
    unittest.main()
