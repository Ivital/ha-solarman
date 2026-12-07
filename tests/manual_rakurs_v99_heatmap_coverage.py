"""Read-only archive audit, no new polls, no change to comparison tolerance."""
from bisect import bisect_left
from collections import Counter
from datetime import datetime,timedelta
from decimal import Decimal
from statistics import median
from time import monotonic
import json

from standalone import app as a
from standalone import counter_estimates as ce
from standalone.temporal_alignment import counter_intervals

D=Decimal

def emit(label,data):
    print(label,json.dumps(a.serialize(data),ensure_ascii=False),flush=True)

def stats(seq):
    v=sorted(seq)
    return {"n":len(v),"min":v[0],"median":median(v),"p95":v[(95*len(v)+99)//100-1],"max":v[-1]} if v else {"n":0}

def temperature(devices,lo,hi):
    raw=a.analytics_sample_rows(devices,("inverter_temperature",),lo,hi)
    slots={d["id"]:int(d["slot_no"]) for d in devices}
    ts={1:set(),2:set()}
    for r in raw:
        if r["device_id"] in slots and r["v"] is not None:
            ts[slots[r["device_id"]]].add(r["t"])
    ts={k:sorted(v) for k,v in ts.items()}
    for slot,values in ts.items():
        other=ts[3-slot]
        nearest=[]
        for t in values:
            i=bisect_left(other,t)
            candidates=[(abs((other[j]-t).total_seconds()),j) for j in (i-1,i) if 0<=j<len(other)]
            if candidates:nearest.append(min(candidates)[0])
        emit("V99_TEMPERATURE_TIMING",{"slot":slot,"samples":len(values),
             "cadence_s":stats([(y-x).total_seconds() for x,y in zip(values,values[1:])]),
             "nearest_other_s":stats(nearest),
             "nearest_within_seconds":{str(s):sum(x<=s for x in nearest) for s in (2,5,10,15,30,60)},
             "note":"Nearest-distance diagnostics only; these are not accepted pairs."})

def main():
    started=monotonic()
    t=datetime(2026,12,6)
    b=[(t,t+timedelta(seconds=60),"0","0")]
    pts=[(t+timedelta(seconds=s),D(s+10)) for s in (-10,20,50,70)]
    r=counter_intervals(pts,b,t+timedelta(seconds=80))[0]
    assert r["state"]=="estimated" and r["value"]==60
    assert r["first_at"]==pts[1][0] and r["last_at"]==pts[2][0]
    r=counter_intervals([pts[0],pts[-1]],b,t+timedelta(seconds=80))[0]
    assert r["state"]=="estimated" and r["last_at"] is None
    print("V99_ARCHIVE_ANCHOR_FIXTURE=PASS",flush=True)
    with a.app.app_context():
        devices=a.parallel_registered_devices()
        assert len(devices)==2
        day=a.profile_bounds(t,"day")
        temperature(devices,day[0][0],day[-1][1])
        month=a.heatmap_month_bounds("2026-12")
        requests=list(dict.fromkeys(pair for members in a.HEATMAP_METRICS.values() for pair in members))
        cutoff,results,errors=ce.load_estimates(a.open_db,a.archive_signal_evidence,devices,requests,month)
        assert not errors,errors
        for metric,members in a.HEATMAP_METRICS.items():
            report=ce.heatmap(devices,month,cutoff,results,errors,metric,members)
            cells=report["cells"]
            summary=report["summary"]
            assert len(cells)==744==summary["expected_hours"]
            assert dict(Counter(c["state"] for c in cells))==summary["counts"]
            full=[c for c in cells if c["state"] in ("exact","estimated")]
            assert all(c["value"] is not None and c["value"]>=0 for c in full)
            assert all(c["value"] is None for c in cells if c not in full)
            assert all(c["state"]=="future" for c in cells if c["start"]>=cutoff)
            assert not report["aggregation_verified"]
            for cell in cells:
                for reading in cell["readings"]:
                    assert 0<=reading["coverage_pct"]<=100
                    for k in ("first_at","last_at"):
                        if reading[k] is not None:assert cell["start"]<=reading[k]<cell["end"]
            assert summary["complete_total_kwh"]==(sum((c["value"] for c in full),D(0)) if full else None)
            emit("V99_MONTHLY_METRIC",{"metric":metric,"summary":summary,
                 "measured_archive_anchors":sum(r["last_at"] is not None for c in cells for r in c["readings"]),
                 "zero_complete_hours":sum(c["value"]==0 for c in full)})
    emit("V99_HEATMAP_COVERAGE",{"metrics":8,"elapsed_seconds":round(monotonic()-started,3)})
    print("V99_HEATMAP_COVERAGE_AUDIT=COMPLETE",flush=True)

if __name__=="__main__":main()
