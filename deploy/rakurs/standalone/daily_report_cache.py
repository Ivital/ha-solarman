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
            if valid_report(kind,selected,devices,bounds,report):
                reports[key][kind]={"generated_utc":generated.isoformat(),"report":report}
            print(canonical({"day":key,"kind":kind,"state":report.get("state"),
                             "stored":kind in reports[key],"ms":round((monotonic()-started)*1000,3)}),flush=True)
    with web.app.app_context():
        if identity(web.parallel_registered_devices())!=signature:
            raise ValueError("Registration changed during refresh")
    publish(path,signature,reports)
    return sum(len(v) for v in reports.values())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=DEFAULT_PATH)
    parser.add_argument("--day",type=date.fromisoformat,action="append")
    args=parser.parse_args()
    count=refresh(args.output,args.day)
    print("DAILY_REPORTS_STORED="+str(count),flush=True)


if __name__=="__main__":
    main()
