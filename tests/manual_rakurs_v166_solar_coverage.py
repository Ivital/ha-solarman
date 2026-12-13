"""One authenticated read-only acceptance: calendar, PV cache, accuracy."""
from urllib.parse import urlsplit
from manual_rakurs_v173_derived import BASE,check,emit,main

def accept(page,_responses):
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/solar/calendar",timeout=30000) as capture:
        page.goto(BASE+"/#/pv")
    check(capture.value.status==200,"calendar HTTP")
    d=capture.value.json()
    check(d["method"]=="latest_daily_counter_observation_v1" and d["physical_energy_verified"] is False,"scope")
    c=d["coverage"]
    for day,r in c.items():
        check(0<=r["completed_hours"]<=r["calendar_hours"]<=25,"calendar hours")
        check(all(0<=x["recorded_completed_hours"]<=r["completed_hours"] and
                  x["missing_completed_hours"]==r["completed_hours"]-x["recorded_completed_hours"]
                  for x in r["slots"].values()),"coverage")
    page.locator(".solar-day[data-coverage-state]").first.wait_for()
    if page.locator(".solar-day[data-coverage-state='future']").count():
        check(page.locator(".solar-day[data-coverage-state='future']:not(:disabled)").count()==0,"future dates")
    emit("SOLAR_CALENDAR",states={s:sum(r["state"]==s for r in c.values()) for s in ("future","ongoing","complete","partial","missing")})
    page.locator(".solar-tabs").get_by_role("button",name="Погода",exact=True).click()
    box=page.locator(".weather-source-status")
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/weather/status",timeout=30000) as capture:
        box.locator("summary").click()
    check(capture.value.status==200,"source HTTP")
    pv=capture.value.json()["pv_forecast"]
    check(pv["provider_requests"] is False,"read only")
    box.locator("[data-pv-cache-state]").wait_for()
    emit("PV_SOURCE_CACHE",state=pv["state"],provider=pv["configured_provider"],common_hours=pv["common_hours"])
    # Fetch the new accuracy report directly through the authenticated browser context.
    response=page.context.request.get(BASE+"/api/v1/weather/pv-forecast/accuracy?date=2026-12-12&period=day&days=1",timeout=30000)
    check(response.status==200,"accuracy HTTP")
    site=response.json()["site"]
    light=site["daylight"]
    check(light["matched_hours"]<=site["matched_hours"],"matched subset")
    if light["completed_hours"] is not None:
        check(light["matched_hours"]<=light["completed_hours"]<=site["completed_hours"],"daylight coverage")
    emit("PV_DAYLIGHT",**light)

if __name__=="__main__":
    main(accept)
