"""Read-only comparison of counter deltas and V2 power integrals on identical full hours."""
from collections import defaultdict
from datetime import datetime,timedelta
from decimal import Decimal as D
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from manual_rakurs_v173_derived import BASE,main,emit

DAYS=("2026-12-12","2026-12-13","2026-12-14")
SCOPES=("native_branch_sum","master_external_ct")
CHANNELS={"pv_energy_total":("pv","positive_kwh"),"load_energy_total":("load","positive_kwh"),
          "grid_import_total":("grid","positive_kwh"),"grid_export_total":("grid","negative_kwh"),
          "battery_charge_total":("battery","negative_kwh"),"battery_discharge_total":("battery","positive_kwh"),
          "generator_energy_total":("generator","positive_kwh")}

def stamp(t):
    return datetime.fromisoformat(t.replace("Z","+00:00"))

def fetch(page,path,**params):
    response=page.context.request.get(BASE+path+"?"+urlencode(params),timeout=30000,max_redirects=0)
    if response.status!=200:
        raise ValueError("HTTP "+str(response.status))
    return response.json()

def balance(v,reverse=D(0)):
    incoming=sum(v[k] for k in ("pv_energy_total","grid_import_total","battery_discharge_total","generator_energy_total"))
    outgoing=sum(v[k] for k in ("load_energy_total","grid_export_total","battery_charge_total"))+reverse
    return incoming,outgoing,incoming-outgoing

def accept(page,_):
    totals=defaultdict(lambda:defaultdict(D))
    failed=[]
    for day in DAYS:
        try:
            a=datetime.fromisoformat(day).replace(tzinfo=ZoneInfo("Europe/Kyiv"))
            b=a+timedelta(days=1)
            c=fetch(page,"/api/v1/energy/balance",period="day",date=day,method="site-counter-v1")
            p=fetch(page,"/api/v1/parallel/site-history",start=a.isoformat(),end=b.isoformat())
            assert c["method"]=="site_counter_calendar_v1" and c["aggregation_verified"] is False
            assert p["method"]=="site_common_utc5_barrier_v2" and p["generator_source"]=="master_only"
            hours=c["scenarios"]["master_only"]["hours"]
            assert len(hours)==24
            for scope in SCOPES:
                rows=p["scenarios"][scope]["buckets"]
                assert len(rows)==288
                assert stamp(rows[0]["start"])==a and stamp(rows[-1]["end"])==b
                assert all(stamp(x["end"])==stamp(y["start"]) for x,y in zip(rows,rows[1:]))
                day_matched=0
                for i,h in enumerate(hours):
                    part=rows[i*12:(i+1)*12]
                    assert stamp(h["start"])==stamp(part[0]["start"]) and stamp(h["end"])==stamp(part[-1]["end"])
                    assert all(D(str(r["expected_seconds"]))==300 for r in part)
                    if h["state"] not in ("exact","estimated") or not all(r["state"]=="full" and D(str(r["covered_seconds"]))==300 for r in part):
                        continue
                    cv={k:D(str(h["channels"][k])) for k in CHANNELS}
                    pv={k:sum(D(str(r["channels"][ch][direction])) for r in part) for k,(ch,direction) in CHANNELS.items()}
                    reverse=sum(D(str(r["channels"]["generator"]["negative_kwh"])) for r in part)
                    cb=balance(cv)
                    pb=balance(pv,reverse)
                    assert all(abs(v-D(str(h["balance"][k])))<=D("0.000000001") for v,k in zip(cb,("incoming_kwh","outgoing_kwh","residual_kwh")))
                    for k in CHANNELS:
                        t=totals[scope,k]
                        t["counter"]+=cv[k];t["integral"]+=pv[k];t["absolute_hourly_difference"]+=abs(cv[k]-pv[k])
                    t=totals[scope,"balance"]
                    for k,x,y in zip(("incoming","outgoing","residual"),cb,pb):
                        t[k+"_counter"]+=x;t[k+"_integral"]+=y
                    t["generator_reverse_integral"]+=reverse;t["hours"]+=1
                    day_matched+=1
                    emit("SAME_HOUR",date=day,scope=scope,start=h["start"],counter=cv,integral=pv,
                         difference={k:cv[k]-pv[k] for k in CHANNELS},generator_reverse_integral=reverse,
                         counter_residual=cb[2],integral_residual=pb[2])
                emit("SAME_DAY",date=day,scope=scope,matched_hours=day_matched,excluded_hours=24-day_matched)
        except Exception as exc:
            failed.append(day)
            emit("SAME_DAY_ERROR",date=day,error=type(exc).__name__,detail=str(exc)[:200])
    for scope in SCOPES:
        for k in CHANNELS:
            t=totals[scope,k]
            emit("CHANNEL_COMPARISON",scope=scope,channel=k,**t,signed_difference=t["counter"]-t["integral"])
        emit("BALANCE_COMPARISON",scope=scope,**totals[scope,"balance"])
    ok=not failed and all(totals[s,"balance"]["hours"]>0 for s in SCOPES)
    emit("SAME_HOURS_AUDIT",result="COMPLETE" if ok else "INCOMPLETE",failed_days=failed,
         physical_aggregation_verified=False,physical_loss_verified=False,
         note="Counter gross branch sums and V2 signed net flows are different measurement scopes; generator master-only selected in both.")
    if not ok:raise SystemExit(2)

if __name__=="__main__":main(accept)
