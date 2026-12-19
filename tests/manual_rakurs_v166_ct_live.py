"""Installed V166 CT endpoint acceptance. Read only; no session or Modbus writes."""
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from time import perf_counter
from zoneinfo import ZoneInfo
import json

def check(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def emit(label,data):
    print(label,json.dumps(data,ensure_ascii=False,default=str),flush=True)

def stamp(v):
    return datetime.fromisoformat(v.replace("Z","+00:00"))

def number(v):
    n=D(str(v))
    check(n.is_finite(),"Nonfinite value")
    return n

def nonnegative(v):
    n=number(v)
    check(n>=0,"Negative duration or count")
    return n

def seconds(d):
    return D(d.days*86400+d.seconds)+D(d.microseconds)/1000000

def validate(report,day,window,closed):
    check(report.get("method")=="master_external_ct_signed_frames_v1","Wrong method")
    check(report.get("state")=="available","History unavailable: "+str(report.get("reason")))
    check(report.get("source_slot")==1 and report.get("source_scope")=="master_external_ct_only","MASTER source")
    for key in ("physical_direction_verified","continuous_compliance_established","wire_crc_replayed","mode_verified"):
        check(report.get(key) is False,key+" must remain false")
    check(report.get("includes_all_voltage_states") is True and report.get("unit")=="W","Source contract")
    check(report["selected_day"]==day.isoformat() and report["window"]==window,"Wrong selected interval")
    zone=ZoneInfo("Europe/Kyiv")
    lo=(datetime.combine(day,datetime.min.time())+timedelta(hours=6*window)).replace(tzinfo=zone).astimezone(timezone.utc)
    hi=(datetime.combine(day,datetime.min.time())+timedelta(hours=6*(window+1))).replace(tzinfo=zone).astimezone(timezone.utc)
    end=stamp(report["end"])
    check(stamp(report["start"])==lo and lo<end<=hi,"UTC interval")
    if closed:
        check(end==hi,"Incomplete closed interval")
    elapsed=nonnegative(report["elapsed_seconds"])
    covered=nonnegative(report["supported_seconds"])
    unsupported=nonnegative(report["unsupported_seconds"])
    check(elapsed==seconds(end-lo) and covered+unsupported==elapsed,"Coverage partition")
    count=report["accepted_frames"]
    check(type(count) is int and count>0,"No complete frames")
    check(type(report["mixed_phase_frames"]) is int and 0<=report["mixed_phase_frames"]<=count,"Mixed signs")
    check(type(report["rejected_timestamps"]) is int and report["rejected_timestamps"]>=0,"Invalid reject count")
    check(set(report["phases"])=={"L1","L2","L3","total"},"Missing phase")
    for phase,r in report["phases"].items():
        counts=r["counts"]
        times=r["endpoint_seconds"]
        check(set(counts)=={"positive","negative","zero"} and all(type(x) is int and x>=0 for x in counts.values()) and sum(counts.values())==count,"Frame count "+phase)
        check(set(times)=={"positive","negative","zero","transition"} and sum(nonnegative(x) for x in times.values())==covered,"Duration partition "+phase)
        low,high=number(r["min_w"]),number(r["max_w"])
        check(low<=high and (low<0)==bool(counts["negative"]) and (high>0)==bool(counts["positive"]),"Extrema/sign "+phase)
        check(not counts["zero"] or low<=0<=high,"Zero range "+phase)
    check(report.get("settings_scope")=="latest_observed_not_historical","Setting scope")
    check([s["slot"] for s in report["settings"]]==[1,2],"Setting slots")
    for s in report["settings"]:
        check(s["register"]==104 and s["mode_verified"] is False,"Setting identity")
        check(s["state"] in ("fresh","archived"),"Setting unavailable slot "+str(s["slot"]))
        nonnegative(s["value_w"])
        age=nonnegative(s["age_seconds"])
        check((age<=120)==(s["state"]=="fresh"),"Setting freshness")
        stamp(s["observed_at_utc"])
    perf=report["archive_performance"]
    check(perf["select_calls"]==6 and perf["rows"]>=4*count and 0<=perf["unverified_rows"]<=perf["rows"],"Read evidence counts")
    emit("CT_WINDOW_ACCEPTED",{"day":day.isoformat(),"window":window,"coverage_pct":covered*100/elapsed,"state":"PASS"})

def main():
    from standalone.app import app
    from standalone.grid_load_blueprint import grid_ct_evidence
    zone=ZoneInfo("Europe/Kyiv")
    now=datetime.now(zone)
    today=now.date()
    # Use the most recent fully closed six-hour window and a current window
    # only when it has elapsed enough to contain telemetry.
    index=now.hour//6
    day,window=(today,index-1) if index else (today-timedelta(days=1),3)
    windows=[(day,window,True)]
    if (now.hour%6)*60+now.minute>=5:
        windows.append((today,index,False))
    for day,window,closed in windows:
        started=perf_counter()
        with app.test_request_context("/api/v1/grid/ct-evidence?day="+day.isoformat()+"&window="+str(window)):
            response=grid_ct_evidence()
            check(response.status_code==200,"HTTP handler status")
            report=response.get_json()
        emit("CT_HANDLER",{"day":day.isoformat(),"window":window,"elapsed_ms":round((perf_counter()-started)*1000,2),"state":report.get("state"),"reason":report.get("reason")})
        emit("CT_REPORT",report)
        validate(report,day,window,closed)
    print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nCT_LIVE_ACCEPTANCE=PASS")

if __name__=="__main__":
    main()
