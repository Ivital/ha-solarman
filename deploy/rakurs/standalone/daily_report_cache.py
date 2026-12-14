"""Bounded materialized daily reports. MySQL is authoritative.

One atomic, private JSON file, written only by a separate timer/CLI.
A hit requires the current registered device identity, matching calculation
code, exact requested calendar, successful source report and age <= 300s.
Late archive writes are picked up by the next refresh; this is not a
transactionally invalidated cache. A fresh=1 request bypasses it.
"""
import argparse
import hashlib
import json
import os
import tempfile
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

SCHEMA="rakurs-daily-report-v122-1"
MAX_AGE=300
MAX_BYTES=2*1024*1024
MAX_DAYS=2
KINDS=("inverter","energy")
DEFAULT_PATH=Path("/var/cache/rakurs-history/daily-reports.json")


def configured_path():
    explicit=os.environ.get("RAKURS_REPORT_CACHE_FILE")
    if explicit:
        return Path(explicit)
    history=os.environ.get("RAKURS_HISTORY_CACHE_FILE")
    return Path(history).with_name("daily-reports.json") if history else None


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False)


@lru_cache(maxsize=1)
def code_signature():
    root=Path(__file__).resolve().parent
    digest=hashlib.sha256()
    for name in ("app.py","daily_report_cache.py","counter_estimates.py",
                 "counter_calendar.py","temporal_alignment.py","parallel_support.py"):
        digest.update(name.encode()+b"\0"+(root/name).read_bytes()+b"\0")
    return digest.hexdigest()


def identity(devices):
    # Include every selected registration attribute, not just the slot id.
    if len(devices)!=2 or {d.get("slot_no") for d in devices}!={1,2}:
        return None
    ordered=sorted(devices,key=lambda d:d["slot_no"])
    if len({d.get("id") for d in ordered})!=2 or any(not d.get("device_key") for d in ordered):
        return None
    return hashlib.sha256(canonical(ordered).encode()).hexdigest()


def utc(t):
    return t.replace(tzinfo=timezone.utc).isoformat().replace("+00:00","Z")


def valid_report(kind,day,devices,bounds,report):
    if not isinstance(report,dict) or report.get("state")!="available" or not bounds:
        return False
    if kind=="inverter":
        return (report.get("start")==utc(bounds[0][0]) and report.get("end")==utc(bounds[-1][1])
                and report.get("frame_count",0)>0
                and report.get("physical_topology_verified") is False
                and report.get("comparison_physical_simultaneity_verified") is False
                and isinstance(report.get("aligned_comparisons"),dict)
                and [(d.get("slot"),d.get("device_key")) for d in report.get("inverters",[])]
                ==[(d["slot_no"],d["device_key"]) for d in sorted(devices,key=lambda d:d["slot_no"])])
    if kind=="energy":
        return (report.get("date")==day.date().isoformat() and report.get("period")=="day"
                and report.get("counter_scope")=="branch_gross_sum"
                and report.get("aggregation_verified") is False
                and report.get("physical_scope_verified") is False and report.get("errors")==[]
                and [(b.get("start"),b.get("end")) for b in report.get("buckets",[])]
                ==[(utc(lo),utc(hi)) for lo,hi,*_ in bounds])
    return False


def read_report(path,kind,day,devices,bounds,now=None):
    now=datetime.now(timezone.utc) if now is None else now
    try:
        signature=identity(devices)
        if signature is None or kind not in KINDS:
            return None
        with Path(path).open("rb") as source:
            raw=source.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:
            return None
        envelope=json.loads(raw)
        if (envelope["schema"]!=SCHEMA or envelope["code"]!=code_signature()
                or envelope["identity"]!=signature):
            return None
        entry=envelope["reports"][day.date().isoformat()][kind]
        generated=datetime.fromisoformat(entry["generated_utc"])
        if generated.tzinfo is None:
            return None
        age=(now-generated).total_seconds()
        if not 0<=age<=MAX_AGE or not valid_report(kind,day,devices,bounds,entry["report"]):
            return None
        return {**entry["report"],"report_cache":{
            "origin":"materialized_daily_report",
            "generated_utc":entry["generated_utc"],"max_age_seconds":MAX_AGE}}
    except (OSError,ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
        return None


def publish(path,signature,reports):
    path=Path(path)
    payload=canonical({"schema":SCHEMA,"code":code_signature(),"identity":signature,
                       "reports":reports}).encode()
    if len(payload)>MAX_BYTES:
        raise ValueError("Daily report cache size limit")
    # Same directory atomic rename. No writable cache access needed by web.
    fd,name=tempfile.mkstemp(prefix=".daily-reports-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def refresh(path,days=None):
    from . import app as web
    today=datetime.now(ZoneInfo("Europe/Kyiv")).date()
    days=list(days or [today,today-timedelta(days=1)])
    if not 1<=len(days)<=MAX_DAYS or len(set(days))!=len(days) or any(d>today for d in days):
        raise ValueError("Invalid refresh dates")
    with web.app.app_context():
        devices=web.parallel_registered_devices()
    signature=identity(devices)
    if signature is None:
        raise ValueError("Expected two distinct registered slots")
    reports={}
    for day in days:
        selected=datetime.combine(day,datetime.min.time())
        bounds=web.profile_bounds(selected,"day")
        key=day.isoformat()
        reports[key]={}
        for kind,route,handler,params in (
            ("inverter","/api/v1/parallel/inverter-analytics",web.inverter_analytics,{"alignment":"bounded-v1"}),
            ("energy","/api/v1/energy/profile",web.energy_profile,{"period":"day","method":"branch-calendar-v1"})):
            generated=datetime.now(timezone.utc)
            started=monotonic()
            with web.app.test_request_context(route,query_string={"date":key,"fresh":"1",**params}):
                response=handler()
                report=response.get_json()
            if response.status_code!=200:
                raise ValueError("Daily report request failed")
            if kind=="energy":
                publish_calendar_day(path,day,devices,bounds,report)
            if valid_report(kind,selected,devices,bounds,report):
                reports[key][kind]={"generated_utc":generated.isoformat(),"report":report}
            print(canonical({"day":key,"kind":kind,"state":report.get("state"),
                             "stored":kind in reports[key],"ms":round((monotonic()-started)*1000,3)}),flush=True)
    with web.app.app_context():
        if identity(web.parallel_registered_devices())!=signature:
            raise ValueError("Registration changed during refresh")
    publish(path,signature,reports)
    return sum(len(v) for v in reports.values())


# Separate durable, compact per-day counter ledger. Unlike the two-day
# dashboard cache, closed days remain available for calendar aggregation.
# Raw MySQL is authoritative; rebuild affected days after archive repair.
LEDGER_SCHEMA="rakurs-hourly-branch-counter-ledger-v1"
LEDGER_MAX_BYTES=64*1024

def ledger_path(path,day):
    return Path(path).with_name("counter-calendar")/(day.isoformat()+".json")

@lru_cache(maxsize=1)
def ledger_code_signature():
    root=Path(__file__).resolve().parent
    digest=hashlib.sha256()
    for name in ("daily_report_cache.py","counter_estimates.py",
                 "counter_calendar.py","temporal_alignment.py"):
        digest.update(name.encode()+b"\\0"+(root/name).read_bytes()+b"\\0")
    return digest.hexdigest()

def compact_reading(r):
    from decimal import Decimal
    state=r["state"]
    value=r["value"]
    seconds=r["covered_seconds"]
    if state not in ("exact","estimated","partial","invalid","reset","missing","future"):
        raise ValueError("Unexpected hourly counter state")
    if isinstance(seconds,bool) or not isinstance(seconds,(int,float)) or not 0<=seconds<=3600:
        raise ValueError("Invalid hourly coverage")
    if state in ("exact","estimated"):
        if value is None or seconds!=3600:
            raise ValueError("Incomplete full-hour reading")
        value=Decimal(str(value))
        if not value.is_finite() or value<0:
            raise ValueError("Invalid counter delta")
        value=str(value)
    elif value is not None or seconds==3600 or (state!="partial" and seconds):
        raise ValueError("Invalid incomplete reading")
    return [state,value,seconds]

def publish_calendar_day(path,day,devices,bounds,report):
    from .counter_estimates import COUNTERS
    # Allow successfully calculated empty days, never timed-out/sample-capped days.
    if report.get("state") not in ("available","no_matched_intervals"):
        return False
    if not valid_report("energy",datetime.combine(day,datetime.min.time()),devices,bounds,
                        {**report,"state":"available"}):
        return False
    if report.get("method")!="bounded_linear_counter_boundary_v1":
        return False
    signature=identity(devices)
    if signature is None:
        raise ValueError("Unverified device identity")
    cutoff=datetime.fromisoformat(report["cutoff_utc"].replace("Z","+00:00"))
    if cutoff.tzinfo is None or cutoff>datetime.now(timezone.utc):
        raise ValueError("Invalid source cutoff")
    hours=[]
    for b in report["buckets"]:
        values=[]
        for slot in (1,2):
            values.append(compact_reading(b["channels"]["pv"+str(slot)]))
            source=b["primary_branch"] if slot==1 else b["secondary_shared"]
            values.extend(compact_reading(source[k]) for k in COUNTERS[1:])
        hours.append(values)
    dest=ledger_path(path,day)
    dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    payload=canonical({"schema":LEDGER_SCHEMA,"code":ledger_code_signature(),
        "identity":signature,"day":day.isoformat(),"cutoff":cutoff.isoformat(),
        "bounds":[[utc(lo),utc(hi)] for lo,hi,*_ in bounds],"hours":hours}).encode()
    if len(payload)>LEDGER_MAX_BYTES:
        raise ValueError("Counter ledger size limit")
    fd,name=tempfile.mkstemp(prefix=".counter-day-",dir=dest.parent)
    try:
        with os.fdopen(fd,"wb") as out:
            out.write(payload);out.flush();os.fsync(out.fileno())
        os.replace(name,dest)
    finally:
        if os.path.exists(name):os.unlink(name)
    return True

def read_calendar_day(path,day,devices,bounds,now):
    from decimal import Decimal
    from .temporal_alignment import MAX_COUNTER_GAP_SECONDS
    try:
        with ledger_path(path,day).open("rb") as f:
            raw=f.read(LEDGER_MAX_BYTES+1)
        if len(raw)>LEDGER_MAX_BYTES:return None
        entry=json.loads(raw)
        if (entry["schema"]!=LEDGER_SCHEMA or entry["code"]!=ledger_code_signature()
                or entry["identity"]!=identity(devices) or entry["day"]!=day.isoformat()
                or entry["bounds"]!=[[utc(lo),utc(hi)] for lo,hi,*_ in bounds]
                or len(entry["hours"])!=len(bounds)):
            return None
        cutoff=datetime.fromisoformat(entry["cutoff"])
        if cutoff.tzinfo is None or cutoff>now:return None
        closing=bounds[-1][1].replace(tzinfo=timezone.utc)
        if (cutoff<closing+timedelta(seconds=MAX_COUNTER_GAP_SECONDS)
                and (now-cutoff).total_seconds()>MAX_AGE):
            return None
        result=[]
        for values,(lo,hi,*_) in zip(entry["hours"],bounds):
            if len(values)!=12:return None
            row=[]
            for state,value,seconds in values:
                state,value,seconds=compact_reading(dict(state=state,value=value,covered_seconds=seconds))
                if state=="future" and lo<now.replace(tzinfo=None):state="missing"
                if lo>=cutoff.replace(tzinfo=None) and (value is not None or seconds):
                    return None
                row.append(dict(state=state,value=Decimal(value) if value is not None else None,
                                covered_seconds=seconds))
            result.append(row)
        return result
    except (OSError,ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
        return None

def calendar_profile(path,day,period,devices,calendar,day_bounds,now=None):
    from .counter_estimates import COUNTERS,profile,missing_intervals
    from .counter_calendar import hourly_windows,calendar_report
    now=datetime.now(timezone.utc) if now is None else now
    if period not in ("month","year") or identity(devices) is None:
        raise ValueError("Expected registered calendar pair")
    hours=hourly_windows(calendar)
    cutoff=now.replace(tzinfo=None)
    keys=[(slot,key) for slot in (1,2) for key in COUNTERS]
    missing=missing_intervals(hours,cutoff,"not_materialized")
    results={key:list(missing) for key in keys}
    present=[];absent=[]
    zone=ZoneInfo("Europe/Kyiv")
    d=hours[0][0].replace(tzinfo=timezone.utc).astimezone(zone).date()
    today=now.astimezone(zone).date()
    offset=0
    while offset<len(hours):
        bounds=day_bounds(datetime.combine(d,datetime.min.time()),"day")
        n=len(bounds)
        if [(lo,hi) for lo,hi,*_ in hours[offset:offset+n]]!=[(lo,hi) for lo,hi,*_ in bounds]:
            raise ValueError("Calendar day partition mismatch")
        if d<=today:
            rows=read_calendar_day(path,d,devices,bounds,now)
            if rows is None:
                absent.append(d.isoformat())
            else:
                present.append(d.isoformat())
                for i,row in enumerate(rows):
                    for key,value in zip(keys,row):
                        results[key][offset+i]=value
        offset+=n;d+=timedelta(days=1)
    hourly=profile(devices,hours,cutoff,results,{},period,day.date().isoformat(),True)
    result=calendar_report(hourly,calendar,branch_sum=True)
    return {**result,"source":"materialized_hourly_counter_ledger",
            "report_cache":{"origin":"materialized_hourly_counter_ledger",
                "materialized_days":present,"missing_days":absent,
                "historical_replay_requires_explicit_rebuild":True}}

def refresh_calendar(path,first,last):
    from . import app as web
    today=datetime.now(ZoneInfo("Europe/Kyiv")).date()
    if not first<=last<=today or (last-first).days>365:
        raise ValueError("Calendar refresh limited to 366 nonfuture days")
    with web.app.app_context():
        devices=web.parallel_registered_devices()
    expected=identity(devices)
    if expected is None:raise ValueError("Expected registered pair")
    stored=0;failed=[]
    for i in range((last-first).days+1):
        day=first+timedelta(days=i)
        selected=datetime.combine(day,datetime.min.time())
        with web.app.test_request_context("/api/v1/energy/profile",
             query_string={"date":day.isoformat(),"period":"day","method":"branch-calendar-v1","fresh":"1"}):
            report=web.energy_profile().get_json()
        with web.app.app_context():
            if identity(web.parallel_registered_devices())!=expected:
                raise ValueError("Registration changed during calendar refresh")
        ok=publish_calendar_day(path,day,devices,web.profile_bounds(selected,"day"),report)
        stored+=int(ok)
        if not ok:failed.append(day.isoformat())
        print(canonical({"calendar_day":day.isoformat(),"state":report.get("state"),"stored":ok}),flush=True)
    print(canonical({"calendar_days_stored":stored,"failed_days":failed}),flush=True)
    return not failed


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=DEFAULT_PATH)
    parser.add_argument("--day",type=date.fromisoformat,action="append")
    parser.add_argument("--calendar-from",type=date.fromisoformat)
    parser.add_argument("--calendar-through",type=date.fromisoformat)
    args=parser.parse_args()
    if args.calendar_from is not None or args.calendar_through is not None:
        if args.day or args.calendar_from is None or args.calendar_through is None:
            parser.error("Provide both calendar dates without --day")
        if not refresh_calendar(args.output,args.calendar_from,args.calendar_through):
            raise SystemExit(2)
        return
    count=refresh(args.output,args.day)
    print("DAILY_REPORTS_STORED="+str(count),flush=True)


if __name__=="__main__":
    main()
