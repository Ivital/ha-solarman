"""NASA POWER historic weather: offline web reads; explicit administrator import.
Hourly source timestamps are preserved; no inferred plane-of-array irradiance or PV.
"""
import argparse
import calendar
from datetime import date, datetime, timedelta, timezone
import fcntl
import grp
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import time
from urllib.parse import urlencode
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Europe/Kyiv")
UTC = timezone.utc
FIRST = date(2025, 1, 1)
DB = Path("/etc/rakurs/weather-history.sqlite3")
# Native hourly energy per area, not tilted-plane irradiance.
FIELDS = {
    "T2M": ("temperature_c", ("C", "°C"), -90, 65),
    "RH2M": ("humidity_pct", ("%",), 0, 100),
    "WS10M": ("wind_ms", ("m/s",), 0, 120),
    "PRECTOTCORR": ("precipitation_mm", ("mm/hour", "mm/h"), 0, 500),
    "ALLSKY_SFC_SW_DWN": ("ghi_wh_m2", ("Wh/m^2", "Wh/m²"), 0, 2000),
    "CLRSKY_SFC_SW_DWN": ("clear_wh_m2", ("Wh/m^2", "Wh/m²"), 0, 2000),
}
COLS = tuple(x[0] for x in FIELDS.values())
MET_FIELDS = ("T2M","RH2M","WS10M","PRECTOTCORR")
MET_COLS = tuple(FIELDS[k][0] for k in MET_FIELDS)
MET_LAG_DAYS = 3
FULL_LAG_DAYS = 8

def iso(stamp):
    return datetime.fromtimestamp(stamp, UTC).isoformat().replace("+00:00", "Z")

def midnight(d):
    return int(datetime(d.year, d.month, d.day, tzinfo=ZONE).timestamp())

def bounds(day, period):
    if period == "day":
        lo, hi = midnight(day), midnight(day + timedelta(days=1))
        return [(t, t+3600, datetime.fromtimestamp(t, ZONE).strftime("%H:%M %z")) for t in range(lo, hi, 3600)]
    if period == "month":
        dates = [date(day.year, day.month, i) for i in range(1, calendar.monthrange(day.year,day.month)[1]+1)]
        return [(midnight(d), midnight(d+timedelta(days=1)), d.isoformat()) for d in dates]
    if period == "year":
        dates = [date(day.year, m, 1) for m in range(1,13)] + [date(day.year+1,1,1)]
        return [(midnight(a),midnight(b),a.strftime("%Y-%m")) for a,b in zip(dates,dates[1:])]
    raise ValueError("Unknown period")

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def normalize(payload, start, end, diagnostics=None, *, fields=None):
    selected=tuple(FIELDS) if fields is None else tuple(fields)
    if not selected or len(set(selected))!=len(selected) or not set(selected)<=FIELDS.keys():
        raise ValueError("Invalid NASA parameter selection")
    header=payload["header"]
    if header.get("time_standard") != "UTC":
        raise ValueError("NASA POWER response is not UTC")
    fill=header.get("fill_value",-999)
    params=payload["properties"]["parameter"]
    units=payload["parameters"]
    for key in selected:
        _,allowed,_,_=FIELDS[key]
        if units.get(key,{}).get("units") not in allowed:
            raise ValueError("Unexpected NASA unit: "+key)
        if not isinstance(params.get(key),dict):
            raise ValueError("Missing NASA parameter: "+key)
    rows=[]
    counts={key:{reason:0 for reason in ("valid","absent","fill","null","invalid")} for key in selected} if diagnostics is not None else None
    t=datetime.combine(start, datetime.min.time(), UTC)
    stop=datetime.combine(end+timedelta(days=1), datetime.min.time(), UTC)
    while t<stop:
        label=t.strftime("%Y%m%d%H")
        values=[]
        for key,(_,_,low,high) in FIELDS.items():
            if key not in selected:
                values.append(None)
                continue
            val=params[key].get(label)
            if label not in params[key]:
                reason="absent"
            elif val is None:
                reason="null"
            elif isinstance(val,bool) or not isinstance(val,(int,float)) or not math.isfinite(val):
                reason="invalid"
            elif val==fill:
                reason="fill"
            elif not low<=val<=high:
                reason="invalid"
            else:
                reason="valid"
            if counts is not None:counts[key][reason]+=1
            values.append(val if reason=="valid" else None)
        if any(v is not None for v in values):
            rows.append((int(t.timestamp()), *values))
        t+=timedelta(hours=1)
    if diagnostics is not None:
        diagnostics.update({FIELDS[k][0]:v for k,v in counts.items()})
    return rows

def fetch(config,start,end,diagnostics=None,*,fields=None):
    selected=tuple(FIELDS) if fields is None else tuple(fields)
    if not selected or len(set(selected))!=len(selected) or not set(selected)<=FIELDS.keys():
        raise ValueError("Invalid NASA parameter selection")
    q={"parameters":",".join(selected),"community":"RE","longitude":config["longitude"],"latitude":config["latitude"],"start":start.strftime("%Y%m%d"),"end":end.strftime("%Y%m%d"),"format":"JSON","time-standard":"UTC"}
    req=Request("https://power.larc.nasa.gov/api/temporal/hourly/point?"+urlencode(q),headers={"User-Agent":"RAKURS weather history/1"})
    with build_opener(NoRedirect(), ProxyHandler({})).open(req,timeout=45) as response:
        raw=response.read(2_000_001)
    if len(raw)>2_000_000:
        raise ValueError("NASA response exceeds bounded payload")
    return normalize(json.loads(raw),start,end,diagnostics=diagnostics,fields=selected)

def connect_read(path=DB):
    st=path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o027 or st.st_uid!=0:
        raise ValueError("Weather archive must be root-owned, read-only to service")
    return sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True)

def summarize(rows, expected):
    result={"expected_hours":expected,"coverage":{},"available_values":{}}
    for col in COLS:
        vals=[row[col] for row in rows if row[col] is not None]
        result["coverage"][col]=len(vals)
        value=None
        if vals:
            value=round(sum(vals) if col.endswith("_wh_m2") or col=="precipitation_mm" else sum(vals)/len(vals),4)
        result["available_values"][col]=value
        result[col]=value if len(vals)==expected and vals else None
    paired=[row for row in rows if row["ghi_wh_m2"] is not None and row["clear_wh_m2"] is not None]
    actual=sum(row["ghi_wh_m2"] for row in paired) if paired else None
    clear=sum(row["clear_wh_m2"] for row in paired) if paired else None
    result["matched_solar"]={
        "hours":len(paired),"ghi_wh_m2":round(actual,4) if actual is not None else None,
        "clear_wh_m2":round(clear,4) if clear is not None else None,
        "ratio_pct":round(100*actual/clear,4) if clear is not None and clear>0 else None,
    }
    return result

def report(day, period, path=DB):
    intervals=bounds(day,period)
    try:
        connection=connect_read(path)
    except FileNotFoundError:
        return {"state":"not_imported","source":"NASA POWER","buckets":[]}
    with connection:
        connection.row_factory=sqlite3.Row
        metadata=dict(connection.execute("SELECT key,value FROM metadata"))
        extent=connection.execute("SELECT min(stamp),max(stamp) FROM weather").fetchone()
        extents=connection.execute("SELECT "+",".join("min(CASE WHEN "+c+" IS NOT NULL THEN stamp END),max(CASE WHEN "+c+" IS NOT NULL THEN stamp END)" for c in COLS)+" FROM weather").fetchone()
        field_extent={c:{"first_utc":iso(extents[i*2]) if extents[i*2] is not None else None,"last_utc":iso(extents[i*2+1]) if extents[i*2+1] is not None else None} for i,c in enumerate(COLS)}
        rows=connection.execute("SELECT * FROM weather WHERE stamp>=? AND stamp<? ORDER BY stamp",(intervals[0][0],intervals[-1][1])).fetchall()
    connection.close()
    by_stamp={row["stamp"]:row for row in rows}
    buckets=[]
    for lo,hi,label in intervals:
        selected=[by_stamp[t] for t in range(lo,hi,3600) if t in by_stamp]
        buckets.append({"start":iso(lo),"end":iso(hi),"label":label,**summarize(selected,(hi-lo)//3600)})
    return {"state":"available" if rows else "no_data","source":"NASA POWER",
            "kind":"gridded_reanalysis_satellite","time_standard":"UTC","calendar":"Europe/Kyiv",
            "imported_at_utc":metadata.get("imported_at_utc"),"first_utc":iso(extent[0]) if extent[0] is not None else None,
            "last_utc":iso(extent[1]) if extent[1] is not None else None,
            "field_extent":field_extent,"period":period,"date":day.isoformat(),"summary":summarize(rows,(intervals[-1][1]-intervals[0][0])//3600),"buckets":buckets}

def site_identity(config):
    return json.dumps([config["latitude"],config["longitude"]])

def verify_site(con, config):
    stored=con.execute("SELECT value FROM metadata WHERE key='site'").fetchone()
    if stored is None or stored[0]!=site_identity(config):
        raise ValueError("Archive coordinates changed; refusing to mix sites")

def utc_day_start(day):
    return int(datetime.combine(day, datetime.min.time(), UTC).timestamp())

def chunk_coverage(con, start, end):
    lo,hi=utc_day_start(start),utc_day_start(end+timedelta(days=1))
    counts=con.execute("SELECT count(*),"+",".join("count("+c+")" for c in COLS)+
                       " FROM weather WHERE stamp>=? AND stamp<?",(lo,hi)).fetchone()
    return (hi-lo)//3600, dict(zip(("rows",*COLS),counts))

def repair_plan(con,start,end):
    """Exact UTC-day gaps, grouped into bounded requests; no external calls."""
    if not FIRST-timedelta(days=1)<=start<=end or (end-start).days>1096:
        raise ValueError("Invalid repair horizon")
    lo,hi=utc_day_start(start),utc_day_start(end+timedelta(days=1))
    counts={r[0]:r[1:] for r in con.execute(
        "SELECT stamp/86400,count(*),"+",".join("count("+c+")" for c in COLS)+
        " FROM weather WHERE stamp>=? AND stamp<? AND stamp%3600=0 GROUP BY stamp/86400",(lo,hi))}
    plans=[]
    for stamp in range(lo,hi,86400):
        day=datetime.fromtimestamp(stamp,UTC).date()
        missing={k:24-v for k,v in zip(("rows",*COLS),counts.get(stamp//86400,(0,)*(len(COLS)+1))) if v<24}
        if not missing:continue
        previous=plans[-1] if plans else None
        if previous and previous["end"]+timedelta(days=1)==day and previous["fields"]==list(missing) and (day-previous["start"]).days<31:
            previous["end"]=day
            for k,v in missing.items():previous["missing"][k]+=v
        else:
            plans.append({"start":day,"end":day,"fields":list(missing),"missing":missing})
    return [{**p,"start":p["start"].isoformat(),"end":p["end"].isoformat()} for p in plans]


def publish_chunk(config, rows, path, gid):
    """Each valid chunk is a complete atomic archive update; preserve old non-null values."""
    with tempfile.NamedTemporaryFile(dir=path.parent,prefix=".weather-stage-",delete=False) as stage:
        tmp=Path(stage.name)
    try:
        con=sqlite3.connect(tmp)
        try:
            if path.exists():
                old=connect_read(path)
                try:
                    verify_site(old,config)
                    old.backup(con)
                finally:
                    old.close()
            with con:
                con.execute("CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
                con.execute("CREATE TABLE IF NOT EXISTS weather(stamp INTEGER PRIMARY KEY,"+",".join(c+" REAL" for c in COLS)+")")
                updates=",".join(c+"=COALESCE(excluded."+c+",weather."+c+")" for c in COLS)
                con.executemany("INSERT INTO weather VALUES("+",".join("?" for _ in range(1+len(COLS)))+") ON CONFLICT(stamp) DO UPDATE SET "+updates,rows)
                con.executemany("INSERT OR REPLACE INTO metadata VALUES(?,?)",[("site",site_identity(config)),("imported_at_utc",datetime.now(UTC).isoformat())])
            if con.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
                raise ValueError("Weather archive integrity check failed")
        finally:
            con.close()
        os.chown(tmp,0,gid)
        os.chmod(tmp,0o640)
        with tmp.open("rb") as stream:os.fsync(stream.fileno())
        os.replace(tmp,path)
        directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(directory)
        finally:os.close(directory)
    finally:
        tmp.unlink(missing_ok=True)

def import_archive(config,first,last,path=None):
    path=DB if path is None else path
    gid=grp.getgrnam("rakurs").gr_gid
    start=first-timedelta(days=1)
    partial=0
    last_request=None
    while start<=last:
        end=min(last,start+timedelta(days=30))
        if path.exists():
            con=connect_read(path)
            try:
                verify_site(con,config)
                expected,coverage=chunk_coverage(con,start,end)
            finally:con.close()
            if all(n==expected for n in coverage.values()):
                print("NASA_CHUNK_SKIPPED",start,end,"ROWS",expected,flush=True)
                start=end+timedelta(days=1)
                continue
        if last_request is not None:
            time.sleep(max(0,2-(time.monotonic()-last_request)))
        last_request=time.monotonic()
        rows=fetch(config,start,end)
        if rows:
            publish_chunk(config,rows,path,gid)
        if path.exists():
            con=connect_read(path)
            try:expected,coverage=chunk_coverage(con,start,end)
            finally:con.close()
        else:
            expected=(end-start).days*24+24
            coverage=dict.fromkeys(("rows",*COLS),0)
        complete=all(n==expected for n in coverage.values())
        partial+=not complete
        print("NASA_CHUNK",start,end,"EXPECTED",expected,"COVERAGE",json.dumps(coverage),"STATE",("FULL" if complete else "PARTIAL"),flush=True)
        start=end+timedelta(days=1)
    if not path.exists():
        raise ValueError("NASA POWER returned no usable archive data")
    con=connect_read(path)
    try:
        verify_site(con,config)
        n=con.execute("SELECT count(*) FROM weather").fetchone()[0]
        print("NASA_ARCHIVE_ROWS="+str(n))
        expected,coverage=chunk_coverage(con,first-timedelta(days=1),last)
        print("NASA_ARCHIVE_EXPECTED_UTC_HOURS="+str(expected))
        print("NASA_ARCHIVE_COVERAGE="+json.dumps(coverage))
    finally:con.close()
    print("NASA_PARTIAL_CHUNKS="+str(partial))
    return partial

def recent_meteorology(config,today,path=None):
    """Fetch only recent meteorology, not the slower solar product.

    Existing full repair retains its 8-day lag. Both passes use the same
    atomic publisher under the caller's existing archive lock.
    """
    path=DB if path is None else path
    start=max(FIRST,today-timedelta(days=FULL_LAG_DAYS-1))
    end=today-timedelta(days=MET_LAG_DAYS)
    if start>end:raise ValueError("Invalid recent meteorology window")
    def coverage():
        if not path.exists():return (end-start).days*24+24,dict.fromkeys(MET_COLS,0)
        con=connect_read(path)
        try:
            verify_site(con,config)
            n,counts=chunk_coverage(con,start,end)
            return n,{k:counts[k] for k in MET_COLS}
        finally:con.close()
    n,counts=coverage()
    print("NASA_RECENT_MET_RANGE",start,end,flush=True)
    if any(v!=n for v in counts.values()):
        rows=fetch(config,start,end,fields=MET_FIELDS)
        if rows:publish_chunk(config,rows,path,grp.getgrnam("rakurs").gr_gid)
        n,counts=coverage()
    state="complete" if all(v==n for v in counts.values()) else "partial"
    result={"start":start.isoformat(),"end":end.isoformat(),"expected_hours":n,"coverage":counts,"state":state}
    print("NASA_RECENT_MET="+json.dumps(result,sort_keys=True),flush=True)
    return result

def rolling_start(last, days):
    """Bound automatic repair to the approved historical window."""
    if not isinstance(days,int) or isinstance(days,bool) or not 1<=days<=366 or last<FIRST:
        raise ValueError("Invalid NASA rolling window")
    return max(FIRST,last-timedelta(days=days-1))

def main():
    parser=argparse.ArgumentParser()
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument("--apply",action="store_true")
    mode.add_argument("--probe",action="store_true",help="One UTC day, validate response without writing archive")
    mode.add_argument("--plan-repair",action="store_true",help="Local read-only UTC repair plan; no provider calls")
    parser.add_argument("--approve-location-sharing",action="store_true")
    window=parser.add_mutually_exclusive_group()
    window.add_argument("--start",type=date.fromisoformat)
    window.add_argument("--rolling-days",type=int,help="Bounded rolling historical repair window, excluding publication lag")
    parser.add_argument("--end",type=date.fromisoformat)
    parser.add_argument("--recent-meteorology-only",action="store_true",help="Approved bounded recent meteorology repair, without the full solar window")
    args=parser.parse_args()
    today=datetime.now(UTC).date()
    automatic_end=args.end is None
    if args.recent_meteorology_only and (not args.apply or args.start is not None or args.rolling_days is not None or not automatic_end):
        parser.error("Recent meteorology-only requires --apply and no custom dates")
    if automatic_end:args.end=today-timedelta(days=FULL_LAG_DAYS)
    try:
        args.start=rolling_start(args.end,args.rolling_days) if args.rolling_days is not None else (args.start or FIRST)
    except ValueError as exc:
        parser.error(str(exc))
    if not FIRST<=args.start<=args.end<=today-timedelta(days=FULL_LAG_DAYS) or (args.end-args.start).days>1096:
        parser.error("Invalid date range; latest allowed date is eight days ago")
    print("NASA_RANGE",args.start,args.end)
    if args.plan_repair:
        from .solar_forecast import load_config
        config=load_config()
        if not config:raise SystemExit("Site configuration missing")
        con=connect_read(DB)
        try:
            verify_site(con,config)
            plans=repair_plan(con,args.start-timedelta(days=1),args.end)
        finally:con.close()
        for plan in plans:print("NASA_REPAIR_SEGMENT="+json.dumps(plan,sort_keys=True))
        print("NASA_REPAIR_PLAN=PASS SEGMENTS="+str(len(plans))+" PROVIDER_REQUESTS=0")
        return
    if not args.apply and not args.probe:
        print("NASA_ARCHIVE_CHECK=PASS (no network)")
        return
    if os.geteuid()!=0 or not args.approve_location_sharing:
        parser.error("Root and explicit NASA location-sharing approval required")
    from .solar_forecast import load_config
    if args.probe:
        config=load_config()
        if not config:
            raise SystemExit("Configure the site coordinates first")
        diagnostics={}
        rows=fetch(config,args.start,args.start,diagnostics=diagnostics)
        summary=summarize([dict(zip(COLS,r[1:])) for r in rows],24)
        print("NASA_PROBE_ROWS="+str(len(rows)),flush=True)
        print(json.dumps(summary,ensure_ascii=False),flush=True)
        print("NASA_PROBE_FIELD_COUNTS="+json.dumps(diagnostics,sort_keys=True),flush=True)
        if len(rows)!=24 or any(summary["coverage"][k]!=24 for k in COLS):
            print("NASA_PROBE=PARTIAL SQLITE_WRITES=0 MYSQL_WRITES=0 MODBUS_COMMANDS=0",flush=True)
            raise SystemExit(2)
        print("NASA_PROBE=PASS SQLITE_WRITES=0 MYSQL_WRITES=0 MODBUS_COMMANDS=0")
        return
    from .weather_run import track
    kind={35:"nasa_daily",180:"nasa_weekly"}.get(args.rolling_days)
    with track(kind) as outcome:
        config=load_config()
        if not config:
            raise SystemExit("Configure the site coordinates first")
        with open(str(DB)+".lock","a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if args.recent_meteorology_only:
                result=recent_meteorology(config,today)
                partial=result["state"]!="complete"
            else:
                partial=import_archive(config,args.start,args.end)
                if args.rolling_days==35 and automatic_end:
                    # An unavailable recent product must not undo the full repair.
                    time.sleep(2)
                    try:
                        result=recent_meteorology(config,today)
                        partial+=result["state"]!="complete"
                    except (OSError,ValueError,KeyError,TypeError) as exc:
                        print("NASA_RECENT_MET=UNAVAILABLE ERROR_TYPE="+type(exc).__name__,flush=True)
                        partial+=1
        outcome["state"]="partial" if partial else "complete"
        print("NASA_ARCHIVE_IMPORT="+("PARTIAL" if partial else "COMPLETE")+" MYSQL_WRITES=0 MODBUS_COMMANDS=0")

if __name__=="__main__":
    main()
