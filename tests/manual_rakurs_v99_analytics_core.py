"""Run --fixture without SQL. Run --archive under the existing read-only Web
identity against the isolated candidate. No login, database writes or hardware."""
import argparse
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
import json
from time import monotonic

from standalone.temporal_alignment import mutual_pairs,counter_intervals,counter_value
from standalone import counter_estimates as ce
from standalone import app as a

T=datetime(2026,12,6,0,0)
def t(s):return T+timedelta(seconds=s)
def emit(label,data):print(label,json.dumps(a.serialize(data),ensure_ascii=False),flush=True)
def fixture():
    pairs=mutual_pairs([(t(0),1),(t(15),2),(t(30),3)],[(t(1),4),(t(15.5),5),(t(33),6)])
    assert pairs==[(t(0),1,t(1),4),(t(15),2,t(15.5),5)]
    assert not mutual_pairs([(t(0),1),(t(2),2)],[(t(1),3)])
    assert not mutual_pairs([(t(1),1)],[(t(0),2),(t(2),3)])
    assert mutual_pairs([(t(0),1),(t(1),2)],[(t(.8),3)])==[(t(1),2,t(.8),3)]
    assert mutual_pairs([(t(0),0)],[(t(2),0)])==[(t(0),0,t(2),0)]
    assert not mutual_pairs([(t(0),1)],[(t(2.000001),2)])
    for x in ([(t(0),1),(t(0),2)],[(t(1),1),(t(0),2)]):
        try:mutual_pairs(x,[])
        except ValueError:pass
        else:raise AssertionError("duplicate or unsorted pair input")
    buckets=[(t(0),t(60),"0","0"),(t(60),t(120),"1","1")]
    pts=[(t(-10),D(0)),(t(50),D(6)),(t(110),D(12)),(t(130),D(14))]
    rows=counter_intervals(pts,buckets,t(140))
    assert [r["state"] for r in rows]==["estimated","estimated"]
    assert [r["value"] for r in rows]==[D(6),D(6)]
    assert all(r["covered_seconds"]==60 and r["coverage_pct"]==100 for r in rows)
    exact=counter_intervals([(t(0),D(0)),(t(60),D(0)),(t(120),D(2))],buckets,t(130))
    assert [r["state"] for r in exact]==["exact","exact"]
    assert exact[0]["value"]==0 and exact[1]["value"]==2
    partial=counter_intervals([(t(5),D(0)),(t(55),D(5))],buckets,t(130))
    assert partial[0]["state"]=="partial" and partial[0]["value"] is None
    assert partial[0]["covered_kwh"]==5 and partial[0]["covered_seconds"]==50
    assert partial[1]["state"]=="missing"
    invalid=counter_intervals([(t(-1),D(0)),(t(30),None),(t(61),D(2))],buckets,t(130))
    assert invalid[0]["state"]=="invalid" and invalid[0]["value"] is None
    reset=counter_intervals([(t(0),D(20)),(t(60),D(1)),(t(120),D(2))],buckets,t(130))
    assert reset[0]["state"]=="reset" and reset[1]["value"]==1
    gap=counter_intervals([(t(-10),D(0)),(t(130),D(14))],buckets,t(140))
    assert all(r["state"]=="missing" and r["reasons"]==["gap"] for r in gap)
    conflict=counter_intervals([(t(0),D(0)),(t(30),D(3)),(t(30),D(4)),(t(60),D(6))],buckets,t(130))
    assert conflict[0]["state"]=="invalid"
    revised=counter_intervals([(t(0),D(1),"rev-a"),(t(60),D(2),"rev-b"),(t(120),D(3),"rev-b")],buckets,t(130))
    assert revised[0]["state"]=="missing" and revised[0]["reasons"]==["mapping_change"]
    assert revised[1]["state"]=="exact" and revised[1]["value"]==1
    future=counter_intervals([(t(0),D(0)),(t(30),D(1))],buckets,t(40))
    assert future[0]["state"]=="partial" and future[1]["state"]=="future"
    assert counter_value("0","kWh")==0 and counter_value("-1","kWh") is None
    assert counter_value("NaN","kWh") is None and counter_value("1","kW") is None
    # UTC geometry remains monotonic on DST days.
    for day,n in (("2026-03-29",23),("2026-10-25",25)):
        b=a.profile_bounds(datetime.fromisoformat(day),"day")
        assert len(b)==n and all(x[1]==y[0] for x,y in zip(b,b[1:]))
        assert all((x[1]-x[0]).total_seconds()==3600 for x in b)
    devices=[{"id":1,"slot_no":1,"device_key":"d1"},{"id":2,"slot_no":2,"device_key":"d2"}]
    samples=[{"device_id":d,"signal_key":"pv_power","unit":"kW","t":t(offset),"v":value}
             for d,offset,value in ((1,15,2),(2,16,3),(1,30,4),(2,31,5))]
    report=a.inverter_analytics_report(samples,devices,t(0),t(60),aligned=True)
    assert report["comparisons"]["pv_power"]["slot1"]["count"]==0
    p=report["aligned_comparisons"]["pv_power"]
    assert p["matched_pairs"]==2 and p["max_skew_seconds"]==1 and p["absolute_difference"]["mean"]==1
    # Same calendar interval required for all channels; shared secondary reports
    # are compared, not added to primary.
    result={(slot,k):rows for slot in (1,2) for k in ce.COUNTERS}
    prof=ce.profile(devices,buckets,t(140),result,{},"day","2026-12-06",True)
    bal=ce.balance(prof)
    assert bal["summary"]["estimated_intervals"]==2
    assert bal["summary"]["channels"]["load_energy_total"]==12
    assert bal["summary"]["incoming_kwh"]==48 and bal["summary"]["outgoing_kwh"]==36
    assert bal["summary"]["residual_kwh"]==12 and not bal["aggregation_verified"]
    heat=ce.heatmap(devices,buckets,t(140),result,{},"pv",[(1,"pv_energy_total"),(2,"pv_energy_total")])
    assert heat["summary"]["estimated_total_kwh"]==24
    assert heat["summary"]["exact_total_kwh"] is None
    result[2,"pv_energy_total"]=partial
    heat=ce.heatmap(devices,buckets,t(140),result,{},"pv",[(1,"pv_energy_total"),(2,"pv_energy_total")])
    assert all(c["value"] is None for c in heat["cells"])
    print("V99_MATH_FIXTURES=PASS",flush=True)


def archive():
    day=datetime(2026,12,6)
    buckets=a.profile_bounds(day,"day")
    lo,hi=buckets[0][0],buckets[-1][1]
    with a.app.app_context():
        devices=a.parallel_registered_devices()
        assert len(devices)==2 and {int(d["slot_no"]) for d in devices}=={1,2}
        started=monotonic()
        raw=a.analytics_sample_rows(devices,a.ANOMALY_SAMPLE_KEYS,lo,hi)
        assert 0<len(raw)<=a.INVERTER_ANALYTICS_LIMIT
        inv=a.inverter_analytics_report(raw,devices,lo,hi,aligned=True)
        for key,p in inv["aligned_comparisons"].items():
            assert p["matched_pairs"]>=inv["comparisons"][key]["slot1"]["count"]
            assert p["allowed_skew_seconds"]==(30 if key=="inverter_temperature" else 2)
            assert p["max_skew_seconds"] is None or p["max_skew_seconds"]<=p["allowed_skew_seconds"]
            emit("V99_PAIR",{"key":key,"exact_pairs":inv["comparisons"][key]["slot1"]["count"],
                            **{k:p[k] for k in ("matched_pairs","slot1_samples","slot2_samples","unmatched_slot1","unmatched_slot2","max_skew_seconds")}})
        emit("V99_PAIR_ELAPSED",{"rows":len(raw),"seconds":round(monotonic()-started,3)})
        # Existing exact anomaly counters, then paired sample rules. No claim
        # about the not-tested historical load baseline.
        profile=a.build_energy_profile(day,"day",compare_shared=True,devices=devices)
        anomalies=a.anomaly_report(profile,devices,raw,[],aligned=True)
        emit("V99_ANOMALY",{"sample_alignment":anomalies["sample_alignment"],"evaluated":anomalies["evaluated"],
                            "events":len(anomalies["events"]),"physical_fault_verified":False})
        del raw,inv,anomalies
        started=monotonic()
        requests=[(slot,k) for slot in (1,2) for k in ce.COUNTERS]
        cutoff,result,errors=ce.load_estimates(a.open_db,a.archive_signal_evidence,devices,requests,buckets)
        for (slot,k),values in result.items():
            from collections import Counter
            emit("V99_COUNTER",{"slot":slot,"key":k,"states":dict(Counter(r["state"] for r in values)),
                "covered_seconds":sum(r["covered_seconds"] for r in values),
                "complete_kwh":sum((r["value"] for r in values if ce.complete(r)),D(0)),
                "reasons":dict(Counter(reason for r in values for reason in r["reasons"]))})
        b=ce.balance(ce.profile(devices,buckets,cutoff,result,errors,"day",day.date().isoformat(),True))
        emit("V99_BALANCE",{"state":b["state"],"summary":b["summary"],"shared":b["shared_comparison"],
                           "errors":b["errors"],"seconds":round(monotonic()-started,3)})
        assert not errors,"day stream cap"
        assert not b["aggregation_verified"] and not b["physical_loss_verified"]
        assert all(r["balance"] is None or r["state"] in ("estimated","exact") for r in b["buckets"])
        # Monthly PV map is the observed failing use case. Other metrics use
        # this same per-stream kernel, but their monthly runtime is not claimed.
        started=monotonic()
        month=a.heatmap_month_bounds("2026-12")
        members=a.HEATMAP_METRICS["pv"]
        cutoff,result,errors=ce.load_estimates(a.open_db,a.archive_signal_evidence,devices,members,month)
        heat=ce.heatmap(devices,month,cutoff,result,errors,"pv",members)
        assert len(heat["cells"])==744
        assert sum(heat["summary"]["counts"].values())==744
        assert all((c["value"] is not None)==(c["state"] in ("exact","estimated")) for c in heat["cells"])
        emit("V99_PV_HEATMAP",{"state":heat["state"],"summary":heat["summary"],
            "errors":str(errors),"seconds":round(monotonic()-started,3)})
        assert not errors,"monthly PV stream cap"
    print("V99_REAL_ARCHIVE_AUDIT=COMPLETE",flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--fixture",action="store_true")
    p.add_argument("--archive",action="store_true")
    args=p.parse_args()
    if not (args.fixture or args.archive):p.error("choose --fixture and/or --archive")
    if args.fixture:fixture()
    if args.archive:archive()
