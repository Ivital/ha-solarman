"""Authenticated HTTP acceptance of the deployed counter calendar; GET only after login."""
from collections import Counter
from decimal import Decimal as D
from time import monotonic
from urllib.parse import urlencode

from manual_rakurs_v173_derived import BASE, main, emit

KEYS=("pv_energy_total","load_energy_total","grid_import_total","grid_export_total",
      "battery_charge_total","battery_discharge_total","generator_energy_total")
SCOPES=("master_only","branch_sum")
DAY="2026-12-14"

def fetch(page,path,params):
    t=monotonic()
    response=page.context.request.get(BASE+path+"?"+urlencode(params),timeout=30000,max_redirects=0)
    seconds=round(monotonic()-t,3)
    if response.status!=200:
        raise ValueError("HTTP "+str(response.status))
    data=response.json()
    if not isinstance(data,dict):
        raise ValueError("Invalid JSON response")
    return data,seconds

def validate(data,period):
    if data.get("method")!="site_counter_calendar_v1" or data.get("state")=="unavailable":
        raise ValueError("Calendar unavailable: "+str(data.get("reason")))
    assert data["period"]==period and data["date"]==DAY
    assert data["aggregation_verified"] is False
    assert set(data["scenarios"])==set(SCOPES)
    output={}
    for scope in SCOPES:
        scenario=data["scenarios"][scope]
        assert scenario["state"]!="sample_limit"
        summary=scenario["summary"]
        rows=scenario["hours"]
        n={"day":24,"month":744,"year":8760}[period]
        assert len(rows)==summary["calendar_hours"]==n
        assert len({r["start"] for r in rows})==n
        good=[r for r in rows if r["state"] in ("exact","estimated")]
        assert len(good)==summary["matched_hours"]
        assert summary["elapsed_complete_hours"]+summary["future_hours"]+summary["ongoing_hours"]==n
        assert len(good)<=summary["elapsed_complete_hours"]
        assert all(r["balance"] is None and r["channels"] is None for r in rows if r["state"] not in ("exact","estimated"))
        if not good:
            raise ValueError("No accepted hours")
        totals={k:sum((D(str(r["channels"][k])) for r in good),D(0)) for k in KEYS}
        assert totals=={k:D(str(summary["channels"][k])) for k in KEYS}
        for r in good:
            v={k:D(str(r["channels"][k])) for k in KEYS}
            assert all(x.is_finite() and x>=0 for x in v.values())
            a=v["pv_energy_total"]+v["grid_import_total"]+v["battery_discharge_total"]+v["generator_energy_total"]
            b=v["load_energy_total"]+v["grid_export_total"]+v["battery_charge_total"]
            assert D(str(r["balance"]["incoming_kwh"]))==a
            assert D(str(r["balance"]["outgoing_kwh"]))==b
            assert D(str(r["balance"]["residual_kwh"]))==a-b
        for k in ("incoming_kwh","outgoing_kwh","residual_kwh"):
            assert sum((D(str(r["balance"][k])) for r in good),D(0))==D(str(summary[k]))
        stable={r["start"]:r for r in rows if r["local_key"].startswith(DAY)}
        assert len(stable)==24
        output[scope]=stable
        emit("CALENDAR_API_SCOPE",period=period,scope=scope,state=scenario["state"],summary=summary,
             states=dict(Counter(r["state"] for r in rows)))
    return output

def accept(page,_):
    control=None
    failures=[]
    for period in ("day","month","year"):
        try:
            data,seconds=fetch(page,"/api/v1/energy/balance",dict(period=period,date=DAY,method="site-counter-v1"))
            emit("CALENDAR_API_RESPONSE",period=period,seconds=seconds,state=data.get("state"),reason=data.get("reason"))
            stable=validate(data,period)
            if period=="day":
                control=stable
                assert len([r for r in control["branch_sum"].values() if r["state"] in ("exact","estimated")])==24
            else:
                assert control is not None and stable==control, "Closed day differs between periods"
            emit("CALENDAR_API_RESULT",period=period,result="PASS")
        except Exception as exc:
            failures.append(period)
            emit("CALENDAR_API_RESULT",period=period,result="FAIL",error=type(exc).__name__,detail=str(exc)[:200])
    try:
        data,seconds=fetch(page,"/api/v1/energy/hour-boundaries",dict(period="day",date="2026-12-15"))
        assert data["method"]=="hour_boundary_counter_ledger_v1" and data["state"]=="available"
        assert data["aggregation_verified"] is False
        assert len(data["streams"])==14
        spans=data["common_balance"]["spans"]
        emit("BOUNDARY_API",seconds=seconds,accepted=len(data["accepted_boundaries"]),
             rejected=data["rejected_boundaries"],spans=[{k:r[k] for k in ("start","end","state","allocation")} for r in spans])
        assert sum(r["state"]=="continuity_supported" and r["allocation"]=="single_hour" for r in spans)>=2
        emit("BOUNDARY_API_RESULT",result="PASS")
    except Exception as exc:
        failures.append("hour-boundaries")
        emit("BOUNDARY_API_RESULT",result="FAIL",error=type(exc).__name__,detail=str(exc)[:200])
    emit("PERIOD_API_ACCEPTANCE",result="FAIL" if failures else "PASS",failures=failures,
         physical_aggregation_verified=False,archive_replay_performed=False)
    if failures:
        raise SystemExit(2)

if __name__=="__main__":
    main(accept)
