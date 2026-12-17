"""Prototype: private, bounded, atomic Grid report snapshots (no auto-enable).
MySQL remains authoritative. A miss, stale report or fresh=1 must use live reads.
"""
import hashlib
import json
import os
import stat
import tempfile
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEMA="rakurs-grid-materialized-prototype-v1"
KINDS={"verified_grid_day":(1,2),"verified_grid_state":(None,)}
MAX_BYTES=4*1024*1024
CURRENT_AGE=15
CLOSED_AGE=120
ZONE=ZoneInfo("Europe/Kyiv")

def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode()

@lru_cache(maxsize=1)
def code_signature(root):
    h=hashlib.sha256()
    for path in sorted(Path(root).glob("*.py")):
        h.update(path.name.encode()+b"\0"+path.read_bytes()+b"\0")
    h.update(Path(__file__).read_bytes())
    return h.hexdigest()

def key_path(root,kind,day,slot):
    if kind not in KINDS or slot not in KINDS[kind] or type(day) is not date:
        raise ValueError("Invalid Grid cache key")
    return Path(root)/(f"{day.isoformat()}-{kind}-{slot or 'master'}.json")

def stamp(value):
    t=datetime.fromisoformat(value.replace("Z","+00:00"))
    if t.tzinfo is None:
        raise ValueError("Timezone required")
    return t.astimezone(timezone.utc)

def bounds(day):
    return tuple(datetime.combine(d,time.min,ZONE).astimezone(timezone.utc)
                 for d in (day,day+timedelta(days=1)))

def valid_report(kind,day,slot,report,now):
    if not isinstance(report,dict) or report.get("state")!="available":
        return False
    lo,hi=bounds(day)
    if not lo<=now or stamp(report["start"])!=lo:
        return False
    if kind=="verified_grid_day":
        cutoff=stamp(report["cutoff"])
        if (stamp(report["end"])!=hi or report.get("day")!=day.isoformat()
                or report.get("slot_no")!=slot or report.get("scope")!="grid_wide_frame_v1"
                or report.get("physical_verified") is not False
                or report.get("data_source")!="mysql" or not report.get("frames")
                or report.get("complete_day")!=(cutoff==hi)
                or not isinstance(report.get("voltage_digest"),str)):
            return False
    else:
        cutoff=stamp(report["end"])
        if (report.get("method")!="master_voltage_endpoint_full_utc5_v1"
                or report.get("source_slot")!=1 or report.get("outage_verified") is not False
                or report.get("aggregation_verified") is not False
                or not isinstance(report.get("episodes"),list)
                or not isinstance(report.get("states"),dict)):
            return False
    if not lo<cutoff<=min(hi,now):
        return False
    if hi<=now:
        return cutoff==hi
    return (now-cutoff).total_seconds()<=CURRENT_AGE

def publish(root,kind,day,slot,identity,code,generated,report):
    now=datetime.now(timezone.utc)
    if not identity or not code or not valid_report(kind,day,slot,report,now):
        return False
    age=(now-generated).total_seconds()
    max_age=CURRENT_AGE if day==now.astimezone(ZONE).date() else CLOSED_AGE
    if not 0<=age<=max_age:
        return False
    dest=key_path(root,kind,day,slot)
    digest=hashlib.sha256(canonical(report)).hexdigest()
    raw=canonical(dict(schema=SCHEMA,kind=kind,day=day.isoformat(),slot=slot,
                       identity=identity,code=code,generated=generated.isoformat(),
                       digest=digest,report=report))
    if len(raw)>MAX_BYTES:
        return False
    fd,name=tempfile.mkstemp(prefix=".grid-",dir=dest.parent)
    try:
        with os.fdopen(fd,"wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name,dest)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return True

def read(root,kind,day,slot,identity,code,*,now=None,fresh=False):
    if fresh or not identity or not code:
        return None
    now=datetime.now(timezone.utc) if now is None else now
    try:
        path=key_path(root,kind,day,slot)
        if path.is_symlink():
            return None
        with path.open("rb") as source:
            meta=os.fstat(source.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid!=os.geteuid() or meta.st_mode&0o077:
                return None
            raw=source.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:
            return None
        e=json.loads(raw)
        if (e["schema"]!=SCHEMA or e["kind"]!=kind or e["day"]!=day.isoformat()
                or e["slot"]!=slot or e["identity"]!=identity or e["code"]!=code):
            return None
        age=(now-stamp(e["generated"])).total_seconds()
        max_age=CURRENT_AGE if day==now.astimezone(ZONE).date() else CLOSED_AGE
        if not 0<=age<=max_age or not valid_report(kind,day,slot,e["report"],now):
            return None
        if hashlib.sha256(canonical(e["report"])).hexdigest()!=e["digest"]:
            return None
        return e["report"]
    except (OSError,ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
        return None
