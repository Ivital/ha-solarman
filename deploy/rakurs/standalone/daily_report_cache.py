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


def transient_read_error(exc):
    from pymysql.err import OperationalError
    return isinstance(exc,TimeoutError) or (
        isinstance(exc,OperationalError) and bool(exc.args)
        and exc.args[0] in (1205,1213,2006,2013,3024)
    )


def read_daily_handler(web,route,handler,params):
    """Retry one transient failure with a new Flask context/DB connection."""
    for attempt in (1,2):
        try:
            with web.app.test_request_context(route,query_string=params):
                response=handler()
                if response.status_code!=200:
                    raise ValueError("Daily report request failed")
                report=response.get_json()
            if (report.get("state")=="unavailable"
                    and report.get("reason")=="archive_read_or_budget_unavailable"):
                raise TimeoutError("Daily archive read unavailable")
            return report
        except Exception as exc:
            if not transient_read_error(exc) or attempt==2:
                raise
            print(canonical({"daily_read_retry":route,"error":type(exc).__name__}),flush=True)


def refresh(path,days=None):
    from . import app as web
    from .parallel_blueprint import inverter_analytics
    from .grid_load_blueprint import energy_profile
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
    failed=[]
    for day in days:
        selected=datetime.combine(day,datetime.min.time())
        bounds=web.profile_bounds(selected,"day")
        key=day.isoformat()
        reports[key]={}
        for kind,route,handler,params in (
            ("inverter","/api/v1/parallel/inverter-analytics",inverter_analytics,{"alignment":"bounded-v1"}),
            ("energy","/api/v1/energy/profile",energy_profile,{"period":"day","method":"branch-calendar-v1"})):
            generated=datetime.now(timezone.utc)
            started=monotonic()
            try:
                report=read_daily_handler(web,route,handler,{"date":key,"fresh":"1",**params})
            except Exception as exc:
                if not transient_read_error(exc):
                    raise
                failed.append((key,kind))
                # Preserve only still-valid cache entries, without resetting their
                # original age or accepting a stale registration/code signature.
                previous=read_report(path,kind,selected,devices,bounds)
                if previous is not None:
                    metadata=previous.pop("report_cache")
                    reports[key][kind]={"generated_utc":metadata["generated_utc"],"report":previous}
                print(canonical({"day":key,"kind":kind,"state":"unavailable",
                    "retained":previous is not None,"error":type(exc).__name__}),flush=True)
                continue
            if kind=="energy":
                publish_calendar_day(path,day,devices,bounds,report,ledger_revisions(web.open_db,devices))
            if valid_report(kind,selected,devices,bounds,report):
                reports[key][kind]={"generated_utc":generated.isoformat(),"report":report}
            print(canonical({"day":key,"kind":kind,"state":report.get("state"),
                             "stored":kind in reports[key],"ms":round((monotonic()-started)*1000,3)}),flush=True)
        try:
            site_ok=refresh_site_day(path,day,devices)
            print(canonical({"site_calendar_day":key,"stored":site_ok}),flush=True)
        except Exception as exc:
            print(canonical({"site_calendar_day":key,"stored":False,"error":type(exc).__name__}),flush=True)
    with web.app.app_context():
        if identity(web.parallel_registered_devices())!=signature:
            raise ValueError("Registration changed during refresh")
    if not failed or any(reports.values()):
        publish(path,signature,reports)
    if failed:
        # Keep successful independent reports, but surface exhausted retries
        # to systemd rather than claiming a complete refresh.
        raise RuntimeError("Daily archive reads failed after retry: "+canonical(failed))
    return sum(len(v) for v in reports.values())


# Separate durable, compact per-day counter ledger. Unlike the two-day
# dashboard cache, closed days remain available for calendar aggregation.
# Raw MySQL is authoritative; rebuild affected days after archive repair.
LEDGER_SCHEMA="rakurs-hourly-branch-counter-ledger-v2"
LEDGER_MAX_BYTES=64*1024

def ledger_path(path,day):
    return Path(path).with_name("counter-calendar")/(day.isoformat()+".json")

@lru_cache(maxsize=1)
def ledger_code_signature():
    root=Path(__file__).resolve().parent
    digest=hashlib.sha256()
    # app.py only routes the request; the hourly values come from these modules. Hashing app.py
    # invalidated every materialized day on unrelated web releases.
    for name in ("daily_report_cache.py","counter_estimates.py",
                 "counter_calendar.py","temporal_alignment.py","paired_snapshot.py","verified_decode.py"):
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

def publish_calendar_day(path,day,devices,bounds,report,revisions=None):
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
        "identity":signature,"revisions":revisions,"day":day.isoformat(),"cutoff":cutoff.isoformat(),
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

def read_calendar_day(path,day,devices,bounds,now,revisions=None):
    from decimal import Decimal
    from .temporal_alignment import MAX_COUNTER_GAP_SECONDS
    try:
        with ledger_path(path,day).open("rb") as f:
            raw=f.read(LEDGER_MAX_BYTES+1)
        if len(raw)>LEDGER_MAX_BYTES:return None
        entry=json.loads(raw)
        if (entry["schema"]!=LEDGER_SCHEMA or entry["code"]!=ledger_code_signature()
                or entry["identity"]!=identity(devices) or entry.get("revisions")!=revisions
                or entry["day"]!=day.isoformat()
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

def calendar_profile(path,day,period,devices,calendar,day_bounds,now=None,revisions=None):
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
            rows=read_calendar_day(path,d,devices,bounds,now,revisions)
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
    from .grid_load_blueprint import energy_profile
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
            report=energy_profile().get_json()
        with web.app.app_context():
            if identity(web.parallel_registered_devices())!=expected:
                raise ValueError("Registration changed during calendar refresh")
        ok=publish_calendar_day(path,day,devices,web.profile_bounds(selected,"day"),report,
                                ledger_revisions(cli_db(web),devices))
        if day<today:
            try:
                publish_heatmap_day(path,day,devices,cli_db(web))
            except Exception as exc:
                if not transient_read_error(exc):raise
                print(canonical({"heatmap_day":day.isoformat(),"stored":False,"error":type(exc).__name__}),flush=True)
        stored+=int(ok)
        if not ok:failed.append(day.isoformat())
        print(canonical({"calendar_day":day.isoformat(),"state":report.get("state"),"stored":ok,
                         **({"reason":report.get("reason")} if report.get("reason") else {})}),flush=True)
    print(canonical({"calendar_days_stored":stored,"failed_days":failed}),flush=True)
    return not failed


# Independent strict GEN-inclusive ledger. Never reuse the 12-stream legacy
# branch cache or the integrated-power energy rollup for these counter deltas.
SITE_LEDGER_SCHEMA="rakurs-verified-site-counter-day-v1"

def site_ledger_path(path,day):
    return Path(path).with_name("site-counter-calendar")/(day.isoformat()+".json")

@lru_cache(maxsize=1)
def site_ledger_code():
    root=Path(__file__).resolve().parent
    digest=hashlib.sha256()
    for name in ("daily_report_cache.py","counter_estimates.py","counter_calendar.py",
                 "temporal_alignment.py","paired_snapshot.py","verified_decode.py"):
        digest.update(name.encode()+b"\\0"+(root/name).read_bytes()+b"\\0")
    return digest.hexdigest()

def site_ledger_signature(open_db,devices):
    from .counter_estimates import SITE_COUNTERS,site_counter_revisions
    from .paired_snapshot import physical_pair
    if physical_pair(devices) is None:
        raise ValueError("Unverified physical counter pair")
    from . import counter_estimates as ce
    statement_ms=getattr(open_db,"statement_ms",None) or ce.CLI_STATEMENT_MS or 1500
    db=open_db()
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME="+str(int(statement_ms)))
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            cur.execute("SELECT UTC_TIMESTAMP(6) AS cutoff")
            now=cur.fetchone()["cutoff"]
            revisions=[]
            for d in sorted(devices,key=lambda x:x["slot_no"]):
                for key in SITE_COUNTERS:
                    family=site_counter_revisions(cur,d,key)
                    if not family:raise ValueError("Missing commissioned counter binding")
                    revisions.append([d["id"],key,family[0],sorted(family[1:])])
        signature=hashlib.sha256(canonical([identity(devices),revisions]).encode()).hexdigest()
        return signature,now.replace(tzinfo=timezone.utc)
    finally:
        try:db.rollback()
        finally:db.close()

def publish_site_day(path,day,bounds,signature,cutoff,results,errors):
    from .counter_estimates import SITE_COUNTERS
    keys=[(slot,key) for slot in (1,2) for key in SITE_COUNTERS]
    if errors or set(results)!=set(keys) or any(len(results[k])!=len(bounds) for k in keys):
        return False
    if cutoff.tzinfo is not None or not bounds or cutoff>datetime.now(timezone.utc).replace(tzinfo=None):
        raise ValueError("Invalid site ledger cutoff")
    hours=[]
    for i,(lo,hi,*_) in enumerate(bounds):
        readings=[compact_reading(results[k][i]) for k in keys]
        if any(r[0] in ("exact","estimated") and hi>cutoff for r in readings):
            raise ValueError("Complete reading beyond source cutoff")
        hours.append(readings)
    dest=site_ledger_path(path,day)
    dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    payload=canonical({"schema":SITE_LEDGER_SCHEMA,"code":site_ledger_code(),
        "signature":signature,"day":day.isoformat(),"cutoff":utc(cutoff),
        "bounds":[[utc(lo),utc(hi)] for lo,hi,*_ in bounds],"hours":hours}).encode()
    if len(payload)>LEDGER_MAX_BYTES:raise ValueError("Site counter ledger size limit")
    fd,name=tempfile.mkstemp(prefix=".site-day-",dir=dest.parent)
    try:
        with os.fdopen(fd,"wb") as out:
            out.write(payload);out.flush();os.fsync(out.fileno())
        os.replace(name,dest)
    finally:
        if os.path.exists(name):os.unlink(name)
    return True

def read_site_day(path,day,bounds,signature,now):
    from decimal import Decimal
    from .temporal_alignment import MAX_COUNTER_GAP_SECONDS
    try:
        with site_ledger_path(path,day).open("rb") as f:raw=f.read(LEDGER_MAX_BYTES+1)
        if len(raw)>LEDGER_MAX_BYTES:return None
        entry=json.loads(raw)
        if (entry["schema"]!=SITE_LEDGER_SCHEMA or entry["code"]!=site_ledger_code()
                or entry["signature"]!=signature or entry["day"]!=day.isoformat()
                or entry["bounds"]!=[[utc(lo),utc(hi)] for lo,hi,*_ in bounds]
                or len(entry["hours"])!=len(bounds)):
            return None
        cutoff=datetime.fromisoformat(entry["cutoff"].replace("Z","+00:00"))
        if cutoff.tzinfo is None or cutoff>now:return None
        closing=bounds[-1][1].replace(tzinfo=timezone.utc)
        if cutoff<closing+timedelta(seconds=MAX_COUNTER_GAP_SECONDS) and (now-cutoff).total_seconds()>MAX_AGE:
            return None
        result=[]
        for values,(lo,hi,*_) in zip(entry["hours"],bounds):
            if len(values)!=14:return None
            readings=[]
            for state,value,seconds in values:
                state,value,seconds=compact_reading(dict(state=state,value=value,covered_seconds=seconds))
                if state in ("exact","estimated") and hi>cutoff.replace(tzinfo=None):return None
                if lo>=cutoff.replace(tzinfo=None) and (value is not None or seconds):return None
                if state=="future" and lo<now.replace(tzinfo=None):state="missing"
                readings.append(dict(state=state,value=Decimal(value) if value is not None else None,
                                     covered_seconds=seconds))
            result.append(readings)
        return result,cutoff
    except (OSError,ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
        return None

def site_calendar_profile(path,day,period,calendar,day_bounds,signature,now):
    from .counter_estimates import SITE_COUNTERS
    from .counter_calendar import hourly_windows,site_counter_calendar
    if period not in ("month","year"):raise ValueError("Expected month or year")
    hours=hourly_windows(calendar)
    keys=[(slot,k) for slot in (1,2) for k in SITE_COUNTERS]
    missing=dict(state="missing",value=None,covered_seconds=0)
    results={k:[missing]*len(hours) for k in keys}
    zone=ZoneInfo("Europe/Kyiv")
    d=hours[0][0].replace(tzinfo=timezone.utc).astimezone(zone).date()
    today=now.astimezone(zone).date()
    offset=0
    present=[];absent=[];cutoffs={}
    while offset<len(hours):
        bounds=day_bounds(datetime.combine(d,datetime.min.time()),"day")
        n=len(bounds)
        if [(lo,hi) for lo,hi,*_ in hours[offset:offset+n]]!=[(lo,hi) for lo,hi,*_ in bounds]:
            raise ValueError("Site calendar partition mismatch")
        if d<=today:
            cached=read_site_day(path,d,bounds,signature,now)
            if cached is None:
                absent.append(d.isoformat())
            else:
                rows,cutoff=cached
                present.append(d.isoformat());cutoffs[d.isoformat()]=cutoff.isoformat()
                for i,row in enumerate(rows):
                    for key,value in zip(keys,row):results[key][offset+i]=value
        offset+=n;d+=timedelta(days=1)
    report=site_counter_calendar(calendar,now.replace(tzinfo=None),results,{})
    return {**report,"period":period,"date":day.date().isoformat(),
            "source":"materialized_verified_site_counter_ledger",
            "report_cache":{"materialized_days":present,"missing_days":absent,"source_cutoffs":cutoffs,
                            "historical_replay_requires_explicit_rebuild":True}}

def refresh_site_day(path,day,devices):
    from . import app as web
    from .counter_estimates import SITE_COUNTERS,load_estimates
    db=cli_db(web)
    signature,_=site_ledger_signature(db,devices)
    bounds=web.profile_bounds(datetime.combine(day,datetime.min.time()),"day")
    keys=[(slot,key) for slot in (1,2) for key in SITE_COUNTERS]
    cutoff,results,errors=load_estimates(db,None,devices,keys,bounds,site_counters=True)
    with web.app.app_context():
        fresh=web.parallel_registered_devices()
    if site_ledger_signature(web.open_db,fresh)[0]!=signature:
        raise ValueError("Site counter source changed during refresh")
    return publish_site_day(path,day,bounds,signature,cutoff,results,errors)

def refresh_site_calendar(path,first,last):
    from . import app as web
    today=datetime.now(ZoneInfo("Europe/Kyiv")).date()
    if not first<=last<=today or (last-first).days>365:
        raise ValueError("Site calendar refresh limited to 366 nonfuture days")
    with web.app.app_context():devices=web.parallel_registered_devices()
    failed=[]
    for i in range((last-first).days+1):
        day=first+timedelta(days=i)
        try:
            ok=refresh_site_day(path,day,devices)
        except Exception as exc:
            ok=False
            print(canonical({"site_calendar_day":day.isoformat(),**error_fields(exc)}),flush=True)
        if not ok:failed.append(day.isoformat())
        print(canonical({"site_calendar_day":day.isoformat(),"stored":ok}),flush=True)
    print(canonical({"site_calendar_days_stored":(last-first).days+1-len(failed),"failed_days":failed}),flush=True)
    return not failed


# Month heatmap: per closed Kyiv day, the exact hourly branch-counter intervals the live
# branch-bounded-v1 heatmap computes (all six counters of both inverters). Written only by the
# timer/CLI; the web process reads closed days from here and the open day from MySQL. An archive
# import of a day rebuilds that day (refresh_calendar); other late writes need --heatmap-from.
HEATMAP_SCHEMA="rakurs-heatmap-branch-day-v2"
HEATMAP_MAX_BYTES=512*1024

def heatmap_path(path,day):
    return Path(path).with_name("heatmap-days")/(day.isoformat()+".json")

def heatmap_code_signature():
    # The heatmap uses the strict site-counter qualification of the balance calendar (B14).
    return site_ledger_code()

def ledger_revisions(open_db,devices):
    """Commissioned revision families of all counters (B19); None if the pair is not verified."""
    try:
        return site_ledger_signature(open_db,devices)[0]
    except ValueError:
        return None

def cli_db(web):
    """Background refreshes may wait for cold archive pages; web requests keep their own limits."""
    def factory(read_timeout=60):
        return web.open_db(read_timeout=max(read_timeout,60))
    factory.statement_ms=10000
    return factory

def error_fields(exc):
    """Error class and MySQL error number for refresh logs (3024 = statement time limit)."""
    code=exc.args[0] if getattr(exc,"args",None) and isinstance(exc.args[0],int) else None
    return {"error":type(exc).__name__,**({"mysql_errno":code} if code is not None else {})}

def heatmap_streams():
    from .counter_estimates import COUNTERS
    return tuple((slot,key) for slot in (1,2) for key in COUNTERS)

def kyiv_day_hours(day):
    """Hourly UTC buckets of one Kyiv day, in the same shape as app.heatmap_month_bounds."""
    zone=ZoneInfo("Europe/Kyiv")
    start=datetime.combine(day,datetime.min.time()).replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
    stop=datetime.combine(day+timedelta(days=1),datetime.min.time()).replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
    return tuple((start+timedelta(hours=i),start+timedelta(hours=i+1),"","")
                 for i in range(int((stop-start).total_seconds()//3600)))

def _encode_reading(r):
    from decimal import Decimal
    out={}
    for k,v in r.items():
        out[k]=str(v) if isinstance(v,Decimal) else v.isoformat() if isinstance(v,datetime) else v
    return out

def _decode_reading(r):
    from decimal import Decimal
    out=dict(r)
    for k in ("value","covered_kwh"):
        if out.get(k) is not None:
            value=Decimal(out[k])
            if not value.is_finite():raise ValueError("Invalid cached counter value")
            out[k]=value
    for k in ("first_at","last_at"):
        if out.get(k) is not None:out[k]=datetime.fromisoformat(out[k])
    if out.get("state") not in ("exact","estimated","partial","invalid","reset","missing","future"):
        raise ValueError("Unexpected cached heatmap state")
    return out

def publish_heatmap_day(path,day,devices,open_db):
    from .counter_estimates import load_estimates
    from .temporal_alignment import MAX_COUNTER_GAP_SECONDS
    if identity(devices) is None:
        raise ValueError("Unverified device identity")
    signature,_=site_ledger_signature(open_db,devices)
    bounds=kyiv_day_hours(day)
    streams=heatmap_streams()
    cutoff,results,errors=load_estimates(open_db,None,devices,streams,bounds,site_counters=True)
    # Only a closed day whose last interval can no longer change, and never a sample-capped day.
    if errors or cutoff<bounds[-1][1]+timedelta(seconds=MAX_COUNTER_GAP_SECONDS):
        return False
    payload=canonical({"schema":HEATMAP_SCHEMA,"code":heatmap_code_signature(),"identity":signature,
        "day":day.isoformat(),"cutoff":utc(cutoff),"bounds":[[utc(lo),utc(hi)] for lo,hi,*_ in bounds],
        "streams":[[slot,key,[_encode_reading(r) for r in results[slot,key]]] for slot,key in streams]}).encode()
    if len(payload)>HEATMAP_MAX_BYTES:
        raise ValueError("Heatmap day size limit")
    dest=heatmap_path(path,day)
    dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix=".heatmap-day-",dir=dest.parent)
    try:
        with os.fdopen(fd,"wb") as out:
            out.write(payload);out.flush();os.fsync(out.fileno())
        os.replace(name,dest)
    finally:
        if os.path.exists(name):os.unlink(name)
    return True

def read_heatmap_day(path,day,signature,bounds,members):
    """{(slot,key): hourly readings} for a valid closed day, else None. Never raises."""
    from .temporal_alignment import MAX_COUNTER_GAP_SECONDS
    try:
        with heatmap_path(path,day).open("rb") as f:
            raw=f.read(HEATMAP_MAX_BYTES+1)
        if len(raw)>HEATMAP_MAX_BYTES:return None
        entry=json.loads(raw)
        if (entry["schema"]!=HEATMAP_SCHEMA or entry["code"]!=heatmap_code_signature()
                or entry["identity"]!=signature or entry["day"]!=day.isoformat()
                or entry["bounds"]!=[[utc(lo),utc(hi)] for lo,hi,*_ in bounds]):
            return None
        cutoff=datetime.fromisoformat(entry["cutoff"].replace("Z","+00:00")).replace(tzinfo=None)
        if cutoff<bounds[-1][1]+timedelta(seconds=MAX_COUNTER_GAP_SECONDS):
            return None
        stored={(slot,key):readings for slot,key,readings in entry["streams"]}
        out={}
        for member in members:
            readings=stored.get(tuple(member))
            if readings is None or len(readings)!=len(bounds):
                return None
            out[tuple(member)]=[_decode_reading(r) for r in readings]
        return out
    except (OSError,ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
        return None

def refresh_heatmap(path,first,last,force=False):
    from . import app as web
    today=datetime.now(ZoneInfo("Europe/Kyiv")).date()
    if not first<=last<today or (last-first).days>365:
        raise ValueError("Heatmap refresh limited to 366 closed days")
    with web.app.app_context():
        devices=web.parallel_registered_devices()
    if identity(devices) is None:
        raise ValueError("Expected registered pair")
    streams=heatmap_streams()
    db=cli_db(web)
    signature,_=site_ledger_signature(db,devices)
    stored=skipped=0;failed=[]
    for i in range((last-first).days+1):
        day=first+timedelta(days=i)
        if not force and read_heatmap_day(path,day,signature,kyiv_day_hours(day),streams) is not None:
            skipped+=1;continue
        try:
            ok=publish_heatmap_day(path,day,devices,db)
        except Exception as exc:
            if not transient_read_error(exc):raise
            ok=False
            print(canonical({"heatmap_day":day.isoformat(),**error_fields(exc)}),flush=True)
        stored+=int(ok)
        if not ok:failed.append(day.isoformat())
        print(canonical({"heatmap_day":day.isoformat(),"stored":ok}),flush=True)
    print(canonical({"heatmap_days_stored":stored,"heatmap_days_kept":skipped,"failed_days":failed}),flush=True)
    return not failed


def enable_cli_limits():
    """Background refresh only: 10 s per statement and 60 s socket reads instead of 1.5 s / 6 s."""
    from . import app as web, counter_estimates as ce
    ce.CLI_STATEMENT_MS=10000
    original=web.open_db
    if not getattr(original,"cli_limits",False):
        def open_db(*,read_timeout=60):
            return original(read_timeout=max(read_timeout,60))
        open_db.cli_limits=True
        web.open_db=open_db


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=DEFAULT_PATH)
    parser.add_argument("--day",type=date.fromisoformat,action="append")
    parser.add_argument("--calendar-from",type=date.fromisoformat)
    parser.add_argument("--calendar-through",type=date.fromisoformat)
    parser.add_argument("--site-calendar-from",type=date.fromisoformat)
    parser.add_argument("--site-calendar-through",type=date.fromisoformat)
    parser.add_argument("--heatmap-from",type=date.fromisoformat)
    parser.add_argument("--heatmap-through",type=date.fromisoformat)
    parser.add_argument("--heatmap-force",action="store_true")
    args=parser.parse_args()
    # Explicit rebuilds of past days only; the periodic timer run keeps the 60 s unit limit.
    if any(v is not None for v in (args.heatmap_from,args.calendar_from,args.site_calendar_from)):
        enable_cli_limits()
    if args.heatmap_from is not None or args.heatmap_through is not None:
        if args.day or args.calendar_from or args.site_calendar_from or args.heatmap_from is None or args.heatmap_through is None:
            parser.error("Provide both heatmap dates only")
        if not refresh_heatmap(args.output,args.heatmap_from,args.heatmap_through,force=args.heatmap_force):
            raise SystemExit(2)
        return
    if args.site_calendar_from is not None or args.site_calendar_through is not None:
        if args.day or args.calendar_from or args.calendar_through or args.site_calendar_from is None or args.site_calendar_through is None:
            parser.error("Provide both site calendar dates only")
        if not refresh_site_calendar(args.output,args.site_calendar_from,args.site_calendar_through):
            raise SystemExit(2)
        return
    if args.calendar_from is not None or args.calendar_through is not None:
        if args.day or args.calendar_from is None or args.calendar_through is None:
            parser.error("Provide both calendar dates without --day")
        if not refresh_calendar(args.output,args.calendar_from,args.calendar_through):
            raise SystemExit(2)
        return
    count=refresh(args.output,args.day)
    print("DAILY_REPORTS_STORED="+str(count),flush=True)
    if not args.day:
        yesterday=datetime.now(ZoneInfo("Europe/Kyiv")).date()-timedelta(days=1)
        try:
            refresh_heatmap(args.output,yesterday,yesterday)
        except Exception as exc:  # the daily reports above are already published
            print(canonical({"heatmap_refresh":"failed","error":type(exc).__name__}),flush=True)


if __name__=="__main__":
    main()
