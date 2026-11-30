"""Independent CAMS Radiation Service v4.6 archive; local CSV import only."""
import argparse
import csv
from datetime import datetime, timedelta
import fcntl
import grp
import hashlib
import io
import json
import math
import os
from pathlib import Path
import sqlite3
import tempfile

from . import weather_history as nasa

DB=Path("/etc/rakurs/cams-solar.sqlite3")
HEADER="Observation period;TOA;Clear sky GHI;Clear sky BHI;Clear sky DHI;Clear sky BNI;GHI;BHI;DHI;BNI;Reliability"
COLS=("toa_wh_m2","clear_wh_m2","clear_bhi_wh_m2","clear_dhi_wh_m2","clear_bni_wh_m2","ghi_wh_m2","bhi_wh_m2","dhi_wh_m2","bni_wh_m2","reliability")
MAX_BYTES=20_000_000

def stamp(value):
    t=datetime.fromisoformat(value)
    if t.tzinfo is not None or t.minute or t.second or t.microsecond:
        raise ValueError("Expected aligned UT hour without offset")
    return int(t.replace(tzinfo=nasa.UTC).timestamp())

def parse_csv(raw, config):
    if len(raw)>MAX_BYTES:
        raise ValueError("CAMS CSV too large")
    metadata={}
    lines=[]
    header=False
    for line in raw.decode("utf-8-sig").splitlines():
        if line.startswith("#"):
            text=line[1:].strip()
            if text==HEADER:
                header=True
            elif ":" in text:
                k,v=text.split(":",1)
                metadata[k.strip()]=v.strip()
        elif line.strip():
            if not header:
                raise ValueError("Missing exact CAMS header")
            lines.append(line)
    if metadata.get("File format version")!="2" or not metadata.get("Title","").startswith("CAMS Radiation Service v4.6 all-sky irradiation"):
        raise ValueError("Unsupported CAMS product/version")
    if metadata.get("Time reference")!="Universal time (UT)" or metadata.get("Summarization (integration) period")!="0 year 0 month 0 day 1 h 0 min 0 s":
        raise ValueError("CAMS must be hourly UT")
    if metadata.get("uom")!='"Wh m-2" [unit]':
        raise ValueError("Unexpected radiation units")
    lat=float(metadata["Latitude (positive North, ISO 19115)"])
    lon=float(metadata["Longitude (positive East, ISO 19115)"])
    altitude=float(metadata["Altitude (m)"])
    if not all(math.isfinite(x) for x in (lat,lon,altitude)) or abs(lat-config["latitude"])>.0001 or abs(lon-config["longitude"])>.0001 or not -500<=altitude<=9000:
        raise ValueError("CAMS coordinates or altitude invalid for configured site")
    first=stamp(metadata["Date begin (ISO 8601)"])
    end=stamp(metadata["Date end (ISO 8601)"])
    if not nasa.utc_day_start(nasa.FIRST-timedelta(days=1))<=first<end<=int(datetime.now(nasa.UTC).timestamp()) or end-first>3*366*86400:
        raise ValueError("Invalid CAMS archive extent")
    rows=[]
    previous=first
    for row in csv.reader(lines,delimiter=";"):
        if len(row)!=11:
            raise ValueError("Invalid CAMS column count")
        a,b=map(stamp,row[0].split("/"))
        if a!=previous or b-a!=3600:
            raise ValueError("CAMS duplicate, gap or wrong interval")
        vals=[float(x) for x in row[1:]]
        if any(not math.isfinite(v) or not 0<=v<=2000 for v in vals[:-1]) or not math.isfinite(vals[-1]) or not 0<=vals[-1]<=1:
            raise ValueError("Invalid CAMS numeric value")
        if abs(vals[5]-vals[6]-vals[7])>.01 or abs(vals[1]-vals[2]-vals[3])>.01:
            raise ValueError("CAMS component balance failed")
        rows.append((a,*vals))
        previous=b
    if not rows or previous!=end:
        raise ValueError("CAMS file extent inconsistent")
    return rows,{"site":nasa.site_identity(config),"source":"CAMS Radiation Service v4.6",
                 "latitude":str(lat),"longitude":str(lon),"altitude_m":str(altitude),
                 "generated":metadata.get("File generated on",""),"sha256":hashlib.sha256(raw).hexdigest(),
                 "imported_at_utc":datetime.now(nasa.UTC).isoformat()}

def publish(rows,metadata,path=DB):
    gid=grp.getgrnam("rakurs").gr_gid
    with tempfile.NamedTemporaryFile(dir=path.parent,prefix=".cams-stage-",delete=False) as stream:
        tmp=Path(stream.name)
    try:
        # Replacement requires the full old time span, not a destructive partial update.
        if path.exists():
            old=nasa.connect_read(path)
            try:
                old_metadata=dict(old.execute("SELECT key,value FROM metadata"))
                lo,hi=old.execute("SELECT min(stamp),max(stamp) FROM solar").fetchone()
                if old_metadata.get("site")!=metadata["site"] or lo<rows[0][0] or hi>rows[-1][0]:
                    raise ValueError("CAMS replacement would lose old coverage or change site")
            finally:old.close()
        con=sqlite3.connect(tmp)
        try:
            with con:
                con.execute("CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
                con.execute("CREATE TABLE solar(stamp INTEGER PRIMARY KEY,"+",".join(c+" REAL NOT NULL" for c in COLS)+")")
                con.executemany("INSERT INTO solar VALUES("+",".join("?" for _ in range(1+len(COLS)))+")",rows)
                con.executemany("INSERT INTO metadata VALUES(?,?)",metadata.items())
            if con.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
                raise ValueError("CAMS integrity failure")
        finally:con.close()
        os.chown(tmp,0,gid)
        os.chmod(tmp,0o640)
        with tmp.open("rb") as stream:os.fsync(stream.fileno())
        os.replace(tmp,path)
        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:tmp.unlink(missing_ok=True)

def solar_summary(rows, expected):
    values={}
    for col in ("ghi_wh_m2","clear_wh_m2"):
        v=[r[col] for r in rows]
        values[col]=round(sum(v),4) if v else None
    return {"hours":len(rows),"expected_hours":expected,"available_values":values,
            **{k:v if len(rows)==expected else None for k,v in values.items()}}

def aggregate(lo,hi,nasa_rows,cams_rows):
    n=[r for t,r in nasa_rows.items() if lo<=t<hi and r["ghi_wh_m2"] is not None and r["clear_wh_m2"] is not None]
    c=[r for t,r in cams_rows.items() if lo<=t<hi and r["reliability"]>0]
    nm={r["stamp"]:r for r in n}
    cm={r["stamp"]:r for r in c}
    overlap=sorted(nm.keys()&cm.keys())
    selected=[nm[t] if t in nm else cm[t] for t in sorted(nm.keys()|cm.keys())]
    expected=(hi-lo)//3600
    ns=solar_summary([nm[t] for t in overlap],expected)
    cs=solar_summary([cm[t] for t in overlap],expected)
    ng=ns["available_values"]["ghi_wh_m2"]
    cg=cs["available_values"]["ghi_wh_m2"]
    return {"nasa":solar_summary(n,expected),"cams":{**solar_summary(c,expected),
                "components":{k:round(sum(r[k] for r in c),4) if c else None for k in COLS if k!="reliability"},
                "reliability_mean":round(sum(r["reliability"] for r in c)/len(c),6) if c else None,
                "reliability_min":min((r["reliability"] for r in c),default=None),
                "reliability_below_one":sum(r["reliability"]<1 for r in c)},
            "selected":{**solar_summary(selected,expected),"source_hours":{"nasa":len(nm),"cams":len(cm.keys()-nm.keys())}},
            "overlap":{"hours":len(overlap),"nasa_ghi_wh_m2":ng,"cams_ghi_wh_m2":cg,
                       "cams_minus_nasa_pct":round(100*(cg-ng)/ng,4) if ng is not None and ng>0 else None}}

def report(day,period,path=DB,nasa_path=nasa.DB):
    intervals=nasa.bounds(day,period)
    lo,hi=intervals[0][0],intervals[-1][1]
    try:con=nasa.connect_read(path)
    except FileNotFoundError:return {"state":"not_imported","buckets":[]}
    try:
        con.row_factory=sqlite3.Row
        meta=dict(con.execute("SELECT key,value FROM metadata"))
        extent=con.execute("SELECT min(stamp),max(stamp) FROM solar").fetchone()
        c={r["stamp"]:dict(r) for r in con.execute("SELECT * FROM solar WHERE stamp>=? AND stamp<?",(lo,hi))}
    finally:con.close()
    n={}
    try:con=nasa.connect_read(nasa_path)
    except FileNotFoundError:con=None
    if con is not None:
        try:
            con.row_factory=sqlite3.Row
            nm=dict(con.execute("SELECT key,value FROM metadata"))
            if nm.get("site")!=meta.get("site"):
                raise ValueError("CAMS and NASA site mismatch")
            n={r["stamp"]:dict(r) for r in con.execute("SELECT stamp,ghi_wh_m2,clear_wh_m2 FROM weather WHERE stamp>=? AND stamp<?",(lo,hi))}
        finally:con.close()
    return {"state":"available" if c or n else "no_data","source":"CAMS Radiation Service v4.6",
            "imported_at_utc":meta.get("imported_at_utc"),"sha256":meta.get("sha256"),
            "first_utc":nasa.iso(extent[0]),"end_utc":nasa.iso(extent[1]+3600),
            "summary":aggregate(lo,hi,n,c),
            "buckets":[{"start":nasa.iso(a),"end":nasa.iso(b),"label":label,**aggregate(a,b,n,c)} for a,b,label in intervals]}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("csv",type=Path)
    parser.add_argument("--sha256",required=True)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    if os.geteuid()!=0:
        parser.error("Run as root")
    from .solar_forecast import load_config
    config=load_config()
    if not config:
        raise SystemExit("Site configuration required")
    with args.csv.open("rb") as stream:raw=stream.read(MAX_BYTES+1)
    if hashlib.sha256(raw).hexdigest()!=args.sha256.lower():
        raise SystemExit("CSV SHA256 mismatch")
    rows,meta=parse_csv(raw,config)
    print("CAMS_ROWS="+str(len(rows)))
    print("CAMS_FIRST="+nasa.iso(rows[0][0]),"CAMS_END="+nasa.iso(rows[-1][0]+3600))
    print("CAMS_RELIABILITY_MIN="+str(min(r[-1] for r in rows)))
    print("CAMS_CSV_VALID=PASS")
    if args.apply:
        with open(str(DB)+".lock","a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            publish(rows,meta)
        print("CAMS_IMPORT=COMPLETE NASA_WRITES=0 MYSQL_WRITES=0 MODBUS_COMMANDS=0")

if __name__=="__main__":
    main()
