#!/usr/bin/env python3
"""Read-only V109 acceptance against the deployed counter ledger."""
from datetime import date,timedelta
from decimal import Decimal as D
from statistics import median
from time import monotonic

from standalone.app import app,battery_analytics,battery_night_plan,energy_balance,energy_heatmap

def read(fn,path):
    t=monotonic()
    with app.test_request_context(path):
        response=fn()
        data=response.get_json()
    assert response.status_code==200,path
    assert data["counter_scope"]=="branch_gross_sum",path
    assert data["physical_scope_verified"] is False,path
    assert data["aggregation_verified"] is False,path
    print("QUERY_SECONDS",round(monotonic()-t,3),path,flush=True)
    return data

def dec(v):return D(str(v))

def main():
    day="2026-12-07"
    method="&method=branch-calendar-v1"
    q="?period=day&date="+day+method
    with app.app_context():
        b=read(energy_balance,"/api/v1/energy/balance"+q)
        a=read(battery_analytics,"/api/v1/battery/analytics"+q+"&capacity_kwh=30.72&net=1")
        assert a["system_equivalent_full_cycles"] is None
        assert a["statistics_source_slot"]==1
        matched={x["start"]:x for x in a["buckets"] if x["energy"] is not None}
        assert matched
        checks=0
        for row in b["buckets"]:
            if not row["balance"]:continue
            actual=matched[row["start"]]["energy"]
            for k in ("charge","discharge"):
                assert dec(actual[k+"_kwh"])==dec(row["common"]["channels"]["battery_"+k+"_total"])
                checks+=1
        s=a["summary"]
        assert checks>0
        for k in ("charge","discharge"):
            assert sum(dec(x["energy"][k+"_kwh"]) for x in matched.values())==dec(s[k+"_kwh"])
            assert sum(dec(x[k+"_kwh"]) for x in a["branch_totals"])==dec(s[k+"_kwh"])
        assert abs(dec(s["equivalent_full_cycles"])-(dec(s["charge_kwh"])+dec(s["discharge_kwh"]))/D("61.44"))<=D("0.000001")
        print("BATTERY_BALANCE_PARITY=PASS",checks)
        print("BATTERY_MATCHED_HOURS",s["matched_intervals"],"CHARGE",s["charge_kwh"],"DISCHARGE",s["discharge_kwh"],"GROSS_THROUGHPUT",s["throughput_kwh"],"GROSS_CYCLE_PROXY",s["equivalent_full_cycles"])
        net=a.get("common_energy_estimate",{})
        print("NET_ESTIMATE_STATE",net.get("state"),"NET_THROUGHPUT",net.get("net_throughput_kwh"))
        month=read(battery_analytics,"/api/v1/battery/analytics?period=month&date="+day+method)
        selected=next(x for x in month["buckets"] if x["local_key"]==day)
        assert selected["matched_hours"]==s["matched_intervals"]
        for k in ("charge","discharge","throughput"):
            assert dec(selected["energy"][k+"_kwh"])==dec(s[k+"_kwh"])
        print("BATTERY_DAY_MONTH_PARITY=PASS")
        heat=read(energy_heatmap,"/api/v1/energy/heatmap?month=2026-12&metric=load&method=branch-bounded-v1")
        plan=read(battery_night_plan,"/api/v1/battery/night-plan?period=day&date=2026-12-08"+method+
                  "&capacity_kwh=30.72&initial_soc=50&reserve_soc=20&grid_charge_kw=2&charge_hours=4&start_hour=0&pv_mode=zero")
        groups={}
        for c in heat["cells"]:
            if "2026-12-01"<=c["day"]<="2026-12-07" and c["state"] in ("exact","estimated"):
                groups.setdefault((c["hour"],c["fold"]),[]).append(dec(c["value"]))
        from datetime import datetime
        from zoneinfo import ZoneInfo
        checked=available=0
        for h in plan["hours"]:
            local=datetime.fromisoformat(h["start"].replace("Z","+00:00")).astimezone(ZoneInfo("Europe/Kyiv"))
            values=groups.get((local.hour,local.fold),[])
            assert h["history_samples"]==len(values)
            expected=median(values) if len(values)>=3 else None
            if expected is None:assert h["load_kwh"] is None
            else:
                assert abs(dec(h["load_kwh"])-expected)<=D("0.000001")
                available+=1
            checked+=1
        assert checked==24
        assert plan["control_commands"] is False
        print("NIGHT_LOAD_PARITY=PASS",checked,"AVAILABLE_HOURS",available,"STATE",plan["state"])
        if plan["summary"]:print("NIGHT_SCENARIO_LOAD_KWH",plan["summary"]["load_kwh"])
    print("RAKURS_V109_PREFLIGHT=PASS")

if __name__=="__main__":main()
