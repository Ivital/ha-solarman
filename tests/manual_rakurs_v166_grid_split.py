"""Office DOM and a matched-interval audit of the two Deye reports and CT #1."""
from datetime import date
from decimal import Decimal as D
from urllib.parse import parse_qs, urlsplit

from manual_rakurs_v166_site import SCOPES, STEP, bounds, live, utc
from manual_rakurs_v173_derived import BASE, check, emit, main, num

DAY = date(2026, 12, 12)  # Match the operator's original 36.692 kWh discrepancy.
EPS = D("0.000001")


def grid_split(day, branches, site):
    lo,hi = bounds(day)
    check(branches["scope"]=="common_eight_stream_history" and branches["signal_key"]=="grid_power"
          and branches["branch_history"]=="common_signed_mean_v1" and branches["history_grid"]=="utc5_clipped_v1"
          and branches["grid_source"]=="native_grid_report", "branch contract")
    check(site["method"]=="site_common_utc5_barrier_v2" and site["generator_source"]=="master_only", "site contract")
    check(all(d["aggregation_verified"] is False and d["physical_loss_verified"] is False
              and d["data_source"]=="mysql" for d in (site,branches)), "source claims")
    check(utc(branches["first"])==utc(site["start"])==lo and
          utc(branches["last"])==utc(site["end"])==hi, "window mismatch")
    groups=site["scenarios"]
    check(all(groups[k]["grid_source"]==k for k in SCOPES), "grid identities")
    reports=[branches["buckets"]]+[groups[k]["buckets"] for k in SCOPES]
    expected=(hi-lo)//STEP
    check(all(len(r)==expected for r in reports), "incomplete axis")
    samples=[]
    for i,rows in enumerate(zip(*reports)):
        t=lo+i*STEP
        for r in rows:
            check(utc(r["start"])==t and utc(r["end"])==t+STEP and num(r["expected_seconds"])==300,
                  "misaligned interval")
            support=num(r["covered_seconds"])
            check(0<=support<=300 and r["state"]==("full" if support==300 else "partial" if support else "missing"),
                  "bad interval coverage")
        if any(r["state"]!="full" for r in rows):
            continue
        common,native,external=rows
        a,b=(num(common["branch_values"][k]) for k in ("grid1","grid2"))
        net,grid,ct=(num(r["channels"]["grid"]["mean_kw"]) for r in rows)
        check(abs(a+b-net)<=EPS and abs(net-grid)<=EPS, "branch sum vs native history "+t.isoformat())
        difference=num(native["residual_kwh"])-num(external["residual_kwh"])
        check(abs((grid-ct)/12-difference)<=EPS, "balance delta "+t.isoformat())
        samples.append((t,a,b,grid,ct))
    check(samples, "no shared full intervals")
    def rounded(v):
        return str(v.quantize(EPS))
    def kwh(values):
        return rounded(sum(values)/12)
    summary={"date":day.isoformat(),"matched":len(samples),"expected":expected,
             "excluded":expected-len(samples),"physical_verified":False,
             "net_kwh":{key:kwh(r[i] for r in samples)
                        for i,key in enumerate(("slot1","slot2","sum","ct1"),1)}}
    # On a common interval sum - CT1 = slot2 + (slot1 - CT1).
    # Duration-weighted absolute differences prevent cancellation of opposite errors.
    for key,index in (("slot1",1),("slot2",2),("sum",3)):
        gaps=[r[index]-r[4] for r in samples]
        summary[key+"_minus_ct1"]={"net_kwh":kwh(gaps),
            "mean_abs_kw":rounded(sum(map(abs,gaps))/len(gaps)),
            "max_abs_kw":rounded(max(map(abs,gaps)))}
    peak=max(samples,key=lambda r:abs(r[3]-r[4]))
    summary["peak"]={"start_utc":peak[0].isoformat(),"kw":[rounded(v) for v in peak[1:]]}
    return summary


def office(page,responses):
    pair=live(page,responses,"load")
    trace=pair["publication_trace"]
    check(len(trace)==pair["read_attempts"] and trace[-1]["state"]=="available","publication trace")
    emit("OFFICE_PAIR",batch=pair["batch_id"],trace=trace,core_span_s=pair["core_span_seconds"])
    # Same exact core frames. Keep CT #2 out of the measured site boundary.
    slots=[]
    for slot,d in enumerate(pair["devices"],1):
        fields=d["fields"]
        keys=[k for k in ("p3_0168","p3_0184") if fields.get(k,{}).get("signal_key")=="grid_power"]
        check(len(keys)==1,"native grid field")
        def watts(key):
            f=fields[key]
            check(f["frame_id"]==pair["frame_ids"][slot-1] and f["unit"]=="W" and
                  f["observed_at_utc"]==fields["p3_0211"]["observed_at_utc"],"grid frame")
            return num(f["value"])
        slots.append(dict(slot=slot,field=keys[0],native_w=watts(keys[0])))
        if slot==1:
            phases=[watts("p3_%04d"%i) for i in (176,177,178)]
            slots[-1].update(ct_phases_w=phases,ct_total_w=watts("p3_0179"),
                             ct_sum_minus_total_w=sum(phases)-watts("p3_0179"))
    emit("GRID_FRAME",batch=pair["batch_id"],slots=slots,physical_verified=False)


def archive(page):
    lo,hi=bounds(DAY)
    def get(path,**params):
        response=page.context.request.get(BASE+"/api/v1/"+path,max_redirects=0,timeout=20000,
            params=dict(start=lo.isoformat(),end=hi.isoformat(),**params))
        check(response.status==200,path+" HTTP "+str(response.status))
        result=response.json()
        check(result.get("state")!="unavailable",path+" "+str(result.get("reason")))
        return result
    branches=get("history/range",key="grid_power",net="1",method="aligned-v1",grid="utc5")
    site=get("parallel/site-history")
    emit("GRID_SPLIT",**grid_split(DAY,branches,site))


def accept(page,responses):
    failed=[]
    for name,run in (("office",lambda:office(page,responses)),("grid_split",lambda:archive(page))):
        try:
            run()
        except Exception as exc:
            failed.append(name)
            detail=str(exc)[:180] if isinstance(exc,(ValueError,KeyError)) else type(exc).__name__
            emit("REVIEW",stage=name,detail=detail)
            if name=="office":
                for r in reversed(list(responses)):
                    if parse_qs(urlsplit(r.url).query).get("site")==["1"]:
                        try:
                            p=r.json()["paired_snapshot"]
                            emit("OFFICE_TRACE",batch=p.get("batch_id"),state=p.get("state"),trace=p.get("publication_trace"))
                        except Exception:
                            emit("OFFICE_TRACE",state="body_unavailable")
                        break
    check(not failed,"review "+",".join(failed))


if __name__=="__main__":
    main(accept)
