"""One browser session, two bounded stored period reads. No Modbus or writes."""
from decimal import Decimal as D
from time import perf_counter
from urllib.parse import urlsplit,parse_qs
from manual_rakurs_v173_derived import BASE, check, emit, main, num

EPS=D("1e-8")

def verify(data,period):
    n=data["common_energy_estimate"]
    check(data["method"]=="battery_period_rollup_view_v1" and data["period"]==period
          and data["counter_scope"]=="not_included" and data["statistics_scope"]=="not_included"
          and data["aggregation_verified"] is False and n["source"]=="stored_daily_rollups","scope")
    rows=data["daily_rows"]
    check(len(rows)==n["elapsed_days"],"day inventory")
    check(sum(r["coverage_state"] in ("full","partial") for r in rows)==n["available_days"],"available days")
    check(n["performance"]["select_calls"]<=10,"bounded reads")
    for r in rows:
        c,e=num(r["covered_seconds"]),num(r["elapsed_seconds"])
        check(0<=c<=e and r["start"]<r["end"],"bounds")
        if r["coverage_state"] in ("missing","needs_rebuild"):
            check(r["net_charge_kwh"] is None and r["net_discharge_kwh"] is None and c==0,"missing")
        else:
            check(r["coverage_state"]==("full" if c==e else "partial"),"coverage state")
    check(abs(sum(num(r["covered_seconds"]) for r in rows)-num(n["covered_seconds"]))<EPS,"coverage")
    check(n["available_days"]>0,"no stored rollup data")
    for k in ("net_charge_kwh","net_discharge_kwh"):
        check(abs(sum(num(r[k]) for r in rows if r[k] is not None)-num(n[k]))<EPS,"energy "+k)
    return n

def accept(page,_responses):
    page.goto(BASE+"/#/battery")
    page.locator(".battery-tabs").get_by_role("button",name="Енергетика",exact=True).click()
    box=page.locator(".battery-energy-analytics")
    box.locator("input[type=date]").evaluate("el=>{el.value='2026-12-12';el.dispatchEvent(new Event('change',{bubbles:true}))}")
    for period in ("month","year"):
        if period=="year":box.get_by_label("Період АКБ").select_option(period)
        start=perf_counter()
        with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/battery/analytics" and parse_qs(urlsplit(r.url).query).get("rollup_only")==["1"],timeout=30000) as caught:
            if period=="month":box.locator("summary").click()
            else:box.get_by_role("button",name="Розрахувати оборот АКБ").click()
        check(caught.value.status==200,"HTTP")
        data=caught.value.json()
        n=verify(data,period)
        box.locator(".battery-period-table").wait_for()
        check(box.locator(".battery-period-table tr[data-day]").count()==n["elapsed_days"],"DOM days")
        check(box.locator(".product-energy-profile [data-energy-series]").count()==2,"chart metrics")
        emit("BATTERY_PERIOD",period=period,ms=round((perf_counter()-start)*1000),
             available_days=n["available_days"],elapsed_days=n["elapsed_days"],
             coverage_pct=n["coverage_pct"],charge=n["net_charge_kwh"],discharge=n["net_discharge_kwh"],
             select_calls=n["performance"]["select_calls"],physical_verified=False)

if __name__=="__main__":
    main(accept)
