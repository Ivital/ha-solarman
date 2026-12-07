"""Isolated calendar acceptance. Read-only MySQL; no hardware activity."""
from datetime import datetime,timedelta
from decimal import Decimal as D
from time import monotonic
import json

from standalone import app as a
from standalone import counter_estimates as ce
from standalone.counter_calendar import hourly_windows,calendar_report
from standalone.temporal_alignment import paired_signal_frames

def emit(label,obj):
    print(label,json.dumps(a.serialize(obj),ensure_ascii=False),flush=True)

def fixture():
    t=datetime(2026,12,6)
    groups=[(t,t+timedelta(hours=3),"A","A")]
    hours=hourly_windows(groups)
    def reading(state,v=None):
        return {"state":state,"value":D(v) if v is not None else None,
                "covered_seconds":3600 if v is not None else 0}
    ok=[reading("exact","1"),reading("estimated","2"),reading("estimated","3")]
    data={(slot,k):list(ok) for slot in (1,2) for k in ce.COUNTERS}
    data[1,"pv_energy_total"][0]=reading("missing")
    data[2,"pv_energy_total"][2]=reading("missing")
    devices=[{"id":1,"slot_no":1,"device_key":"a"},{"id":2,"slot_no":2,"device_key":"b"}]
    hourly=ce.profile(devices,hours,hours[-1][1],data,{},"day","2026-12-06",True)
    r=calendar_report(hourly,groups)
    b=r["buckets"][0]
    assert b["channels"]["pv1"]["available_kwh"]==5
    assert b["channels"]["pv2"]["available_kwh"]==3
    assert b["channels"]["pv"]["available_kwh"]==4
    assert b["channels"]["pv"]["value"] is None
    assert b["channels"]["pv"]["complete_hours"]==1
    assert b["common"]["matched_hours"]==1
    assert b["common"]["channels"]["load_energy_total"]==2
    assert b["balance"]["incoming_kwh"]==8 and b["balance"]["outgoing_kwh"]==6
    assert r["summary"]["matched_seconds"]==3600
    assert not r["aggregation_verified"]
    assert r["allocation_bounds_state"]=="not_evaluated_for_estimated_windows"
    frames=[(t,{(1,"inverter_temperature"):D(40),(1,"pv_power"):D(1)}),
            (t+timedelta(seconds=16),{(2,"inverter_temperature"):D(42),(2,"pv_power"):D(2)})]
    assert len(paired_signal_frames(frames,"inverter_temperature"))==1
    assert not paired_signal_frames(frames,"pv_power")
    for d,n in (("2026-03-29",23),("2026-10-25",25)):
        assert len(hourly_windows(a.profile_bounds(datetime.fromisoformat(d),"day")))==n
    assert len(hourly_windows(a.profile_bounds(datetime(2024,1,1),"year")))==8784
    print("V99_CALENDAR_FIXTURE=PASS",flush=True)

def main():
    fixture()
    with a.app.app_context():
        devices=a.parallel_registered_devices()
        assert len(devices)==2
        date=datetime(2026,12,6)
        day=a.profile_bounds(date,"day")
        raw=a.analytics_sample_rows(devices,("inverter_temperature",),day[0][0],day[-1][1])
        inv=a.inverter_analytics_report(raw,devices,day[0][0],day[-1][1],aligned=True)
        p=inv["aligned_comparisons"]["inverter_temperature"]
        assert p["matched_pairs"]>0 and p["max_skew_seconds"]<=30
        assert p["allowed_skew_seconds"]==30
        emit("V99_TEMPERATURE_PAIRS",p)
        # A single consistent snapshot across all calendar resolutions.
        started=monotonic()
        year=a.profile_bounds(date,"year")
        hours=hourly_windows(year)
        requests=[(s,k) for s in (1,2) for k in ce.COUNTERS]
        cutoff,result,errors=ce.load_estimates(a.open_db,a.archive_signal_evidence,devices,requests,hours)
        assert not errors,errors
        summaries={}
        for period in ("day","month","year"):
            bounds=a.profile_bounds(date,period)
            selected=[i for i,h in enumerate(hours) if bounds[0][0]<=h[0]<bounds[-1][1]]
            h=[hours[i] for i in selected]
            assert h==hourly_windows(bounds)
            values={key:[series[i] for i in selected] for key,series in result.items()}
            hourly=ce.profile(devices,h,cutoff,values,{},period,date.date().isoformat(),True)
            report=calendar_report(hourly,bounds)
            assert len(report["buckets"])==len(bounds)
            summary=report["summary"]
            assert summary["expected_intervals"]==len(h)
            assert summary["matched_intervals"]==sum(b["common"]["matched_hours"] for b in report["buckets"])
            assert summary["matched_seconds"]==sum(b["common"]["matched_seconds"] for b in report["buckets"])
            for key in ce.BALANCE_KEYS:
                total=sum((b["common"]["channels"][key] for b in report["buckets"] if b["common"]["channels"] is not None),D(0))
                if summary["channels"] is not None:assert abs(total-summary["channels"][key])<=D("0.000000001")
            for b in report["buckets"]:
                for c in b["channels"].values():
                    assert c["complete_hours"]<=c["expected_hours"]
                    assert (c["value"] is not None)==(c["complete_hours"]==c["expected_hours"])
            summaries[period]=report
            emit("V99_CALENDAR_PERIOD",{"period":period,"state":report["state"],"summary":summary,
                "calendar_buckets":len(bounds),"pv_available_kwh":sum((b["channels"]["pv"]["available_kwh"] for b in report["buckets"] if b["channels"]["pv"]["available_kwh"] is not None),D(0)),
                "consumption":report["consumption"]})
        d=summaries["day"]["summary"]
        m=summaries["month"]["buckets"][5]
        y=summaries["year"]["buckets"][11]
        assert d["matched_intervals"]==m["common"]["matched_hours"]
        assert m["common"]["channels"] is not None and d["channels"] is not None
        assert all(abs(d["channels"][k]-m["common"]["channels"][k])<=D("0.000000001") for k in ce.BALANCE_KEYS)
        assert y["common"]["matched_hours"]==summaries["month"]["summary"]["matched_intervals"]
        emit("V99_CALENDAR_PARITY",{"day_month_matched_hours":d["matched_intervals"],
             "month_year_december_matched_hours":y["common"]["matched_hours"],
             "elapsed_seconds":round(monotonic()-started,3)})
    print("V99_CALENDAR_ARCHIVE=COMPLETE",flush=True)

if __name__=="__main__":main()
