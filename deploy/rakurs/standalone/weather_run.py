"""Small root-written, web-readable import receipts; no private request details."""
from contextlib import contextmanager
from datetime import datetime,timezone,timedelta
import grp
import json
import os
from pathlib import Path
import stat
import tempfile

DIRECTORY=Path("/etc/rakurs")
KINDS=("nasa_daily","nasa_weekly","cams_daily")
STATES=("running","complete","partial","failed")

def path_for(kind,directory=DIRECTORY):
    if kind not in KINDS:raise ValueError("Unknown weather job")
    return directory/("weather-run-"+kind+".json")

def now_utc():
    return datetime.now(timezone.utc).isoformat().replace("+00:00","Z")

def write_receipt(kind,value,directory=DIRECTORY):
    target=path_for(kind,directory)
    fd,name=tempfile.mkstemp(prefix=".weather-run-",dir=target.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as stream:
            json.dump(value,stream,separators=(",",":"),allow_nan=False)
            stream.flush()
            os.fchown(stream.fileno(),0,grp.getgrnam("rakurs").gr_gid)
            os.fchmod(stream.fileno(),0o640)
            os.fsync(stream.fileno())
        os.replace(name,target)
        dfd=os.open(target.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(dfd)
        finally:os.close(dfd)
    finally:Path(name).unlink(missing_ok=True)

@contextmanager
def track(kind,directory=DIRECTORY):
    # A manual historic import has no scheduled-job identity.
    if kind is None:
        yield {}
        return
    started=now_utc()
    state={"state":"running","started_at_utc":started}
    write_receipt(kind,state,directory)
    outcome={"state":"complete"}
    try:
        yield outcome
    except BaseException:
        write_receipt(kind,{"state":"failed","started_at_utc":started,"finished_at_utc":now_utc()},directory)
        raise
    else:
        final=outcome.get("state")
        if final not in ("complete","partial"):
            final="failed"
        write_receipt(kind,{"state":final,"started_at_utc":started,"finished_at_utc":now_utc()},directory)

def read_receipt(kind,now,directory=DIRECTORY):
    try:
        fd=os.open(path_for(kind,directory),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"r",encoding="utf-8") as stream:
            st=os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode & 0o022 or st.st_size>4096:
                return {"state":"unavailable"}
            value=json.load(stream)
        state=value.get("state")
        if state not in STATES:return {"state":"unavailable"}
        started=datetime.fromisoformat(value["started_at_utc"].replace("Z","+00:00"))
        if started.tzinfo is None or started>now+timedelta(minutes=5):
            return {"state":"unavailable"}
        result={"state":state,"started_at_utc":started.isoformat()}
        if state=="running":
            if (now-started).total_seconds()>1200:result["state"]="interrupted"
        else:
            finished=datetime.fromisoformat(value["finished_at_utc"].replace("Z","+00:00"))
            if finished.tzinfo is None or not started<=finished<=now+timedelta(minutes=5):
                return {"state":"unavailable"}
            result["finished_at_utc"]=finished.isoformat()
            result["overdue"]=(now-finished).total_seconds()>(8*86400 if kind=="nasa_weekly" else 36*3600)
        return result
    except FileNotFoundError:return {"state":"not_recorded"}
    except (OSError,ValueError,TypeError,AttributeError,KeyError,OverflowError):return {"state":"unavailable"}
