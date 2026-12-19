"""Manual read-only acceptance for V97.17.4.

Run with PYTHONPATH pointing to the isolated staged release, not installed code.
No HTTP authentication changes, no fixture writes, no rollup imports into MySQL.
"""
import json
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal as D
from time import monotonic

from standalone import app as web, grid_load_blueprint as grid_load_routes
from standalone.common_load_profile import (
    METHOD, hourly_profile, validated_hours, references,
)
from standalone.energy_common_window import KEYS
from standalone.common_power_history import build_history
from standalone.energy_net_analytics import load_day
from standalone.energy_period_rollup import utc_midnight, validate_report


def emit(label, value):
    print(label,json.dumps(value,default=str,ensure_ascii=False),flush=True)


def fixture():
    day=date(2026,12,6)
    lo=utc_midnight(day)
    hi=lo+timedelta(hours=1)
    # The two loads vary with opposite ramps. The
    # coincident sum is constant, not the sum of independent maxima.
    streams={}
    for did,ch in KEYS:
        if ch=="load":
            streams[did,ch]=[(lo+timedelta(seconds=i),
                D(1)+D(i)/600 if did==1 else D(11)-D(i)/600)
                for i in range(0,3601,60)]
        else:
            streams[did,ch]=[(lo+timedelta(seconds=i),D(1))
                for i in range(0,3601,60)]
    history=build_history(streams,lo,hi)
    profile=hourly_profile(history)
    assert profile=={"method":METHOD,"hours":[{"start":lo,"mean_kw":D(12),"peak_5min_kw":D(12)}]}
    assert validated_hours(profile,lo,hi)==profile["hours"]
    # Missing observations in any of eight streams make the hour
    # ineligible, rather than replacing a missing report with zero.
    gap={k:list(v) for k,v in streams.items()}
    gap[2,"grid"]=[(t,v) for t,v in gap[2,"grid"]
        if not lo+timedelta(minutes=15)<=t<=lo+timedelta(minutes=20)]
    assert hourly_profile(build_history(gap,lo,hi))["hours"]==[]
    # Zero is a genuine measurement if all eight streams cover the hour.
    zeros={k:[(t,D(0)) for t,v in values] for k,values in streams.items()}
    zero=hourly_profile(build_history(zeros,lo,hi))["hours"][0]
    assert zero["mean_kw"]==zero["peak_5min_kw"]==0
    # Partial last hours never masquerade as complete hours.
    assert hourly_profile(build_history(streams,lo,hi-timedelta(seconds=1)))["hours"]==[]
    # Reject invalid persisted hours, but allow an absent optional profile
    # in older records. Three compatible reference days suffice per hour.
    for invalid in (
        {"method":METHOD,"hours":[{"start":lo,"mean_kw":5,"peak_5min_kw":4}]},
        {"method":METHOD,"hours":[{"start":hi,"mean_kw":1,"peak_5min_kw":1}]},
        {"method":METHOD,"hours":profile["hours"]*2},
        {"method":"other","hours":[]},
    ):
        try:
            validated_hours(invalid,lo,hi)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid profile accepted")
    records=[]
    for n,v in ((1,2),(7,4),(8,6)):
        d=day-timedelta(days=n)
        records.append({"date":d.isoformat(),"report":{
            "last":utc_midnight(d+timedelta(days=1)),
            "load_profile":{"method":METHOD,"hours":[{
                "start":utc_midnight(d),"mean_kw":D(v),"peak_5min_kw":D(v+1)}]}}})
    refs=references(day,history,records)
    assert refs["historical_profile_days"]==3
    assert refs["band"]==[{"start":lo,"end":hi,"low":D(3),"high":D(5),"reference_days":3}]
    assert len(refs["hours"])==2
    assert references(day,history,[])["band"]==[]
    # UTC hours preserve the actual DST day length, not a fixed 24 hours.
    for d,expected in ((date(2026,3,29),23),(date(2026,10,25),25)):
        a,b=utc_midnight(d),utc_midnight(d+timedelta(days=1))
        assert (b-a).total_seconds()==expected*3600
        empty={"buckets":[]}
        assert references(d,empty,[])["hours"]==[]
    emit("SYNTHETIC_PROFILE","PASS")


def main():
    import sys
    fixture()
    day=date.fromisoformat(sys.argv[1])
    lo,hi=utc_midnight(day),utc_midnight(day+timedelta(days=1))
    with web.app.app_context():
        devices=web.parallel_registered_devices()
    assert {d["id"] for d in devices}=={1,2}
    started=monotonic()
    report=load_day(web.open_db,devices,lo,hi,None,
                    include_provenance=True,include_load_profile=True)
    assert report["state"]=="estimated"
    sig,last,covered,_=validate_report(report,lo,hi)
    assert last==hi
    hours=validated_hours(report["load_profile"],lo,hi)
    assert hours
    emit("ROLLUP_PROFILE",{"hours":len(hours),"covered_seconds":covered,
        "source_signature":sig,"performance":report["performance"]})
    # Check the staged route, without making a production HTTP request.
    with web.app.test_request_context("/api/v1/load/profile",
            query_string={"day":day.isoformat(),"net":"1"}):
        response=grid_load_routes.load_profile()
        assert response.status_code==200
        data=response.get_json()
    assert data["state"]=="estimated",data
    assert data["source_signature"]==sig
    assert data["scope"]=="common_eight_stream_estimate"
    assert data["method"]==METHOD and data["aggregation_verified"] is False
    assert data["estimated"] is True
    assert len(data["days"])==7
    frames=data["frames"]
    assert len(frames)==int((hi-lo).total_seconds()/300)
    assert all(f["v"][1:]==[None,None,None] for f in frames)
    assert all((f["v"][0] is not None)==(f["state"]=="full") for f in frames)
    assert all(D(f["v"][0])>=0 for f in frames if f["v"][0] is not None)
    reconstructed={"buckets":[{"start":web.datetime.fromisoformat(f["interval_start"].replace("Z","+00:00")).replace(tzinfo=None),
        "end":web.datetime.fromisoformat(f["interval_end"].replace("Z","+00:00")).replace(tzinfo=None),
        "state":f["state"],"channels":{"load":{"mean_kw":f["v"][0]}}} for f in frames]}
    assert hourly_profile(reconstructed)["hours"]==hours
    assert all(r["reference_days"]>=3 for r in data["band"])
    emit("LIVE_PROFILE",{"frames":len(frames),"states":Counter(f["state"] for f in frames),
        "complete_hours":len(hours),"historical_profile_days":data["historical_profile_days"],
        "week_cells":len(data["hours"]),"reference_hours":len(data["band"]),
        "coverage_pct":data["coverage_pct"]})
    emit("PERFORMANCE",{"elapsed_seconds":round(monotonic()-started,3)})
    print("V97_17_4_COMMON_LOAD_PROFILE=PASS",flush=True)


if __name__=="__main__":
    main()
