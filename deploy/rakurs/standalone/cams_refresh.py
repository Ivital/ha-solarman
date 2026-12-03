"""Opt-in CAMS ADS downloader. No network calls from the web application."""
import argparse
from datetime import date,datetime,timedelta
import fcntl
import json
import logging
import math
import os
from pathlib import Path
import re
import stat
import tempfile

from . import solar_resource as solar
from . import weather_history as nasa
from .solar_forecast import load_config

URL="https://ads.atmosphere.copernicus.eu/api"
DATASET="cams-solar-radiation-timeseries"
CREDENTIALS=Path("/etc/rakurs-cams/.cdsapirc")

def credentials(path=CREDENTIALS):
    parent=path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid!=0 or parent.st_mode & 0o077:
        raise ValueError("Unsafe ADS directory")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"r",encoding="utf-8") as stream:
        st=os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or stat.S_IMODE(st.st_mode)!=0o600 or st.st_size>4096:
            raise ValueError("Unsafe ADS credentials")
        values={}
        for line in stream:
            k,v=line.split(":",1)
            if k.strip() in values:
                raise ValueError("Duplicate ADS credential")
            values[k.strip()]=v.strip()
    if set(values)!={"url","key"} or values["url"]!=URL or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",values["key"]):
        raise ValueError("Invalid ADS configuration")
    return values["key"]

def archive_plan(config,today,path=solar.DB,repair_day=None):
    con=nasa.connect_read(path)
    try:
        meta=dict(con.execute("SELECT key,value FROM metadata"))
        if meta.get("site")!=nasa.site_identity(config) or meta.get("source")!="CAMS Radiation Service v4.6":
            raise ValueError("Archive identity mismatch")
        altitude=float(meta["altitude_m"])
        if not math.isfinite(altitude) or not -500<=altitude<=9000:
            raise ValueError("Invalid altitude")
        first,last=con.execute("SELECT min(stamp),max(stamp) FROM solar").fetchone()
        if last is None:
            raise ValueError("Existing validated archive required")
    finally:
        con.close()
    if repair_day is not None:
        if not nasa.FIRST-timedelta(days=1)<=repair_day<today:
            raise ValueError("Repair day outside permitted archive")
        lo=nasa.utc_day_start(repair_day)
        hi=lo+86400
        if hi<first or lo>last+3600:
            raise ValueError("Repair day would leave an archive gap")
        return repair_day,repair_day,altitude
    # An existing partial current UTC day is not a reason to reject yesterday.
    capped=min(last,nasa.utc_day_start(today)-3600)
    start,end=solar.refresh_window(today,capped)
    return start,end,altitude

def request_for(config,start,end,altitude):
    return {"sky_type":"observed_cloud","location":{"longitude":config["longitude"],"latitude":config["latitude"]},
            "altitude":[str(altitude)],"date":[f"{start}/{end}"],"time_step":"1hour",
            "time_reference":"universal_time","format":"csv"}

def validate_segment(raw,config,start,end,altitude):
    rows,meta=solar.parse_csv(raw,config)
    expected=((end-start).days+1)*24
    if len(rows)!=expected or rows[0][0]!=nasa.utc_day_start(start) or rows[-1][0]+3600!=nasa.utc_day_start(end+timedelta(days=1)):
        raise ValueError("Incomplete requested interval")
    if not math.isclose(float(meta["altitude_m"]),altitude,rel_tol=0,abs_tol=.01):
        raise ValueError("Altitude mismatch")
    return rows,meta

def refresh(config,token,today,path=solar.DB,client_factory=None,repair_day=None):
    # Same lock as administrator CSV imports; keep plan and commit consistent.
    fd=os.open(str(path)+".lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    with os.fdopen(fd,"a") as lock:
        st=os.fstat(lock.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode & 0o022:
            raise ValueError("Unsafe archive lock")
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        start,end,altitude=archive_plan(config,today,path,repair_day=repair_day)
        print("CAMS_REFRESH_RANGE",start,end,flush=True)
        if client_factory is None:
            import cdsapi
            client_factory=cdsapi.Client
        with tempfile.TemporaryDirectory(prefix="rakurs-cams-") as folder:
            target=Path(folder)/"cams.csv"
            client=client_factory(url=URL,key=token,quiet=True,debug=False,timeout=60)
            client.retrieve(DATASET,request_for(config,start,end,altitude),str(target))
            with target.open("rb") as stream:
                raw=stream.read(solar.MAX_BYTES+1)
            rows,meta=validate_segment(raw,config,start,end,altitude)
            return solar.merge_archive(rows,meta,path)

def main():
    parser=argparse.ArgumentParser()
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check",action="store_true")
    mode.add_argument("--apply",action="store_true")
    parser.add_argument("--approve-location-sharing",action="store_true")
    parser.add_argument("--repair-day",type=date.fromisoformat,help="Explicit bounded historical UTC day; never replace the whole archive")
    args=parser.parse_args()
    if os.geteuid()!=0:
        parser.error("Root required")
    if args.apply and not args.approve_location_sharing:
        parser.error("Explicit approval of recurring ADS requests required")
    logging.disable(logging.CRITICAL)
    from .weather_run import track
    try:
        with track("cams_daily" if args.apply and args.repair_day is None else None):
            _execute(args)
    except Exception as exc:
        # Do not log exception text, request payload, signed URL or token.
        status=getattr(getattr(exc,"response",None),"status_code",None)
        print("CAMS_REFRESH=FAIL ERROR_TYPE="+type(exc).__name__)
        if isinstance(status,int):
            print("HTTP_STATUS="+str(status))
        raise SystemExit(1) from None

def _execute(args):
    config=load_config()
    if not config:
        raise ValueError("Site configuration missing")
    token=credentials()
    today=datetime.now(nasa.UTC).date()
    if args.check:
        import cdsapi
        start,end,_=archive_plan(config,today,repair_day=args.repair_day)
        print("CAMS_REFRESH_RANGE",start,end)
        print("CAMS_ADS_PREFLIGHT=PASS (no network)")
        return
    counts=refresh(config,token,today,repair_day=args.repair_day)
    print("CAMS_MERGE="+json.dumps(counts,sort_keys=True))
    print("CAMS_REFRESH=PASS MYSQL_WRITES=0 MODBUS_COMMANDS=0")


if __name__=="__main__":
    main()
