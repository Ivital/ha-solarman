"""Targeted authenticated MPPT yield API/DOM acceptance for one completed day."""
from decimal import Decimal as D
from urllib.parse import parse_qs,urlsplit
from manual_rakurs_v173_derived import BASE,check,emit,main

DAY="2026-12-11"
METHOD="mppt_strict_completed_hour_integral_v1"

def accept(page,_responses):
    calls=[]
    def collect(r):
        if urlsplit(r.url).path=="/api/v1/parallel/mppt-yield":
            calls.append(r)
    page.on("response",collect)
    try:
        page.goto(BASE+"/#/pv")
        day=page.locator(f'.solar-day[aria-label^="{DAY}"]')
        day.wait_for(state="attached")
        calendar=page.locator(".solar-calendar")
        if calendar.get_attribute("open") is None:
            calendar.locator("summary").click()
        day.click()
        box=page.locator(".mppt-yield")
        box.locator("summary").click()
        check(not calls,"MPPT yield must not load automatically")
        with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/parallel/mppt-yield",timeout=30000) as event:
            box.get_by_role("button",name="Розрахувати виробіток MPPT").click()
        r=event.value
        check(r.status==200,"MPPT yield HTTP")
        data=r.json()
        check(data["data_source"]=="mysql" and data["method"]==METHOD and data["date"]==DAY,"contract")
        check(data["state"]=="estimated" and data["calendar_hours"]==24 and data["completed_hours"]==24,"archive coverage")
        check(data["estimated"] is True and all(data[k] is False for k in ("physical_energy_verified","physical_topology_verified","counter_energy","forecast_energy")),"claims")
        check(data["capacity_basis"]=="current_installed_topology","capacity basis")
        expected={"1-1","1-2","2-1"}
        check({t["id"] for t in data["trackers"]}==expected and len(data["trackers"])==3,"tracker scope")
        check({(s["slot"],s["mppt"],s["field_key"]) for s in data["streams"]}=={
            (1,0,"p3_0220"),(2,0,"p3_0220"),(1,1,"p3_0221"),(1,2,"p3_0222"),(2,1,"p3_0221")},"stream scope")
        box.locator("[data-mppt-yield]").last.wait_for()
        for t in data["trackers"]:
            row=box.locator(f'[data-mppt-yield="{t["id"]}"]')
            check(row.count()==1 and row.get_attribute("data-state")==t["state"],"DOM inventory")
            check(row.get_attribute("data-covered")==str(t["covered_hours"]) and row.get_attribute("data-expected")==str(t["expected_hours"]),"DOM coverage")
            check(0<t["covered_hours"]<=24 and len(t["missing_hour_starts"])==24-t["covered_hours"],"measured coverage")
            energy,kwp,specific=(D(str(t[k])) for k in ("estimated_kwh","kwp","specific_kwh_kwp"))
            check(energy>=0 and kwp>0 and abs(energy/kwp-specific)<D("1e-20"),"specific normalization")
            check(D(row.get_attribute("data-energy"))==energy and D(row.get_attribute("data-specific"))==specific,"DOM values")
            emit("MPPT_YIELD_DOM",tracker=t["id"],kwp=kwp,kwh=energy,specific_kwh_kwp=specific,covered=t["covered_hours"],expected=24)
        check(0<data["common_tracker_hours"]<=min(t["covered_hours"] for t in data["trackers"]),"common tracker coverage")
        check(abs(D(str(data["common_tracker_kwh"]))/D(str(data["total_kwp"]))-D(str(data["common_specific_kwh_kwp"])))<D("1e-20"),"common normalization")
        check(box.locator("[data-mppt-yield-comparison]").count()==2,"PV report comparisons")
        for c in data["inverter_comparisons"]:
            check(c["common_hours"]>0 and c["common_hours"]<=min(t["covered_hours"] for t in data["trackers"] if t["slot"]==c["slot"]),"PV common coverage")
            check(abs(D(str(c["pv_report_kwh"]))-D(str(c["mppt_kwh"]))-D(str(c["pv_minus_mppt_kwh"])))<D("1e-20"),"PV residual")
            emit("MPPT_YIELD_COMPARISON",**c)
        check(data["performance"]["elapsed_ms"]<=8000 and len(calls)==1,"budget/lazy request")
        emit("MPPT_YIELD_API",common_hours=data["common_tracker_hours"],common_kwh=data["common_tracker_kwh"],total_kwp=data["total_kwp"],performance=data["performance"],physical_verified=False)
    finally:
        page.remove_listener("response",collect)

if __name__=="__main__":
    main(accept)
    print("V166_MPPT_YIELD_LIVE=PASS G7=OPEN")
