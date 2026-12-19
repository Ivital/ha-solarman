"""Live read-only acceptance of V166 #194, no HTTP credentials or equipment I/O."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from subprocess import check_output
from time import perf_counter
from zoneinfo import ZoneInfo
import json
import os


def emit(label, value):
    print(label, json.dumps(value, ensure_ascii=False, default=str), flush=True)


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def dec(value):
    n=D(str(value))
    check(n.is_finite() and n>=0, "Invalid nonnegative value")
    return n


def stamp(s):
    return datetime.fromisoformat(s.replace("Z","+00:00"))


def duration(a,b):
    d=b-a
    return D(d.days*86400+d.seconds)+D(d.microseconds)/1000000


def accept(report,day):
    keys={"normal_window","all_low","partial_low","outside_window","unknown"}
    check(report.get("method")=="master_voltage_endpoint_full_utc5_v1","Grid method")
    check(report.get("state")=="available","Grid state not available: "+str(report.get("reason")))
    check(report.get("source_slot")==1 and report.get("estimated") is True
          and report.get("outage_verified") is False
          and report.get("aggregation_verified") is False,"Source flags")
    lo,hi=stamp(report["start"]),stamp(report["end"])
    zone=ZoneInfo("Europe/Kyiv")
    expected=datetime.combine(day,datetime.min.time(),tzinfo=zone)
    limit=datetime.combine(day+timedelta(days=1),datetime.min.time(),tzinfo=zone)
    check(lo==expected and lo<=hi<=limit,"Calendar bounds")
    check(abs(dec(report["elapsed_seconds"])-duration(lo,hi))<=D("0.000001"),"Elapsed duration")
    check(dec(report["calendar_seconds"])==duration(expected.astimezone(timezone.utc),limit.astimezone(timezone.utc)),"Calendar duration")
    check(set(report["states"])==keys,"State keys")
    reconstructed={k:{"seconds":D(0),"load_seconds":D(0),"energy_kwh":None} for k in keys}
    cursor=lo
    for e in report["episodes"]:
        a,b=stamp(e["start"]),stamp(e["end"])
        check(a==cursor and a<b<=hi and e["state"] in keys,"Episode coverage or overlap")
        cursor=b
        n=duration(a,b)
        l=dec(e["load_seconds"])
        check(l<=n and l%300==0,"Episode load coverage")
        energy=e["energy_kwh"]
        check((energy is None)==(l==0),"Missing or zero energy semantics")
        if e["state"]!="unknown":
            check(n%300==0,"Classified duration not UTC5")
        row=reconstructed[e["state"]]
        row["seconds"]+=n
        row["load_seconds"]+=l
        if energy is not None:
            row["energy_kwh"]=(row["energy_kwh"] or D(0))+dec(energy)
    check(cursor==hi,"Episode tail")
    for k,expected in reconstructed.items():
        got=report["states"][k]
        for key,v in expected.items():
            w=got[key]
            if v is None:
                check(w is None,"Null mismatch")
            else:
                check(w is not None and abs(dec(w)-v)<=D("0.000001"),"State summary mismatch")
    return sum(r["load_seconds"] for r in reconstructed.values()),sum((r["energy_kwh"] or D(0)) for r in reconstructed.values())


def run():
    # Read only the nonsecret cache setting of the running web service.
    # Never dump the process environment or credentials.
    pid=int(check_output(["systemctl","show","rakurs-standalone.service","-p","MainPID","--value"],text=True).strip())
    check(pid>0,"Web service not running")
    try:
        env=Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        cache=next((v.split(b"=",1)[1].decode() for v in env if v.startswith(b"RAKURS_HISTORY_CACHE_FILE=")),None)
    except PermissionError:
        cache=os.environ.get("RAKURS_HISTORY_CACHE_FILE")
        check(cache,"Cannot determine running service cache configuration")
    if cache:
        check(Path(cache).is_file(),"Configured history cache missing")
        os.environ["RAKURS_HISTORY_CACHE_FILE"]=cache
    else:
        os.environ.pop("RAKURS_HISTORY_CACHE_FILE",None)
    emit("CACHE_CONFIGURATION",{"configured":bool(cache)})
    from standalone.app import app
    from standalone.grid_load_blueprint import load_profile
    def request(day,grid):
        url="/api/v1/load/profile?net=1&day="+day.isoformat()+("&grid_state=only" if grid else "")
        start=perf_counter()
        # Call the existing installed handler in a local request context,
        # not an external authenticated HTTP request; no auth/session writes.
        with app.test_request_context(url):
            response=load_profile()
            check(response.status_code==200,"Handler status")
            result=response.get_json()
        emit("HANDLER",{"day":day.isoformat(),"grid_state":grid,"elapsed_ms":round((perf_counter()-start)*1000,2),
              "state":result.get("state"),"reason":result.get("reason"),"origin":result.get("history_origin")})
        return result

    today=datetime.now(ZoneInfo("Europe/Kyiv")).date()
    closed=today-timedelta(days=1)
    grid=request(closed,True)
    sec,kwh=accept(grid,closed)
    check(sec>0,"Closed day has no complete load intervals")
    profile=request(closed,False)
    check(profile.get("method")=="common_full_5min_means_complete_hour_v1","Profile contract")
    full=[f for f in profile["frames"] if f["state"]=="full" and f["v"][0] is not None
          and duration(stamp(f["interval_start"]),stamp(f["interval_end"]))==300]
    reference=sum((dec(f["v"][0])*D(300)/3600 for f in full),D(0))
    check(sec==len(full)*300,"Closed-day complete load coverage differs")
    check(abs(kwh-reference)<=D("0.00000001"),"Closed-day energy attribution differs")
    emit("CLOSED_DAY_PARITY",{"date":closed.isoformat(),"complete_5min":len(full),
          "profile_energy_kwh":reference,"classified_plus_unknown_kwh":kwh,
          "difference_kwh":kwh-reference,"state":"PASS"})
    emit("CLOSED_DAY_GRID",grid)
    live=request(today,True)
    accept(live,today)
    emit("CURRENT_DAY_GRID",live)
    print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nGRID_STATE_LIVE_ACCEPTANCE=PASS")


if __name__=="__main__":
    run()
