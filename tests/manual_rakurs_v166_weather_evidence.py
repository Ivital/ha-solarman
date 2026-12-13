"""Read-only weather diagnostics and actual browser JSON exports."""
from urllib.parse import urlsplit
import json
from manual_rakurs_v173_derived import BASE,check,emit,main

def accept(page,_responses):
    page.goto(BASE+"/#/pv")
    page.locator(".solar-tabs").get_by_role("button",name="Погода",exact=True).click()
    status=page.locator(".weather-source-status")
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/weather/status",timeout=30000) as caught:
        status.locator("summary").click()
    check(caught.value.status==200,"weather status HTTP")
    data=caught.value.json()
    for source in ("nasa","cams"):
        s=data[source]
        for field in s["fields"]:
            window=field["target_window"]
            check(window["expected_hours"]==2160 and window["available_hours"]+window["missing_hours"]==2160,"target coverage")
        emit("WEATHER_TARGET",source=source,freshness=s.get("freshness_state"),coverage=s.get("target_coverage_state"),fields=s["fields"])
    def export(box,kind):
        with page.expect_download(timeout=15000) as saved:
            box.get_by_role("button",name="Експорт JSON",exact=True).click()
        with open(saved.value.path(),encoding="utf-8") as stream:
            payload=json.load(stream)
        check(payload["kind"]==kind and payload["schema"]=="rakurs-solar-report-v1","export identity")
        return payload["report"]
    check(export(status,"weather-status")==data,"status export parity")
    box=page.locator(".product-weather-history")
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/weather/history",timeout=30000) as caught:
        box.locator("summary").click()
    report=caught.value.json()
    if report["state"]=="available":
        check(export(box,"weather-history")==report,"NASA export parity")
    # Local-only combined resource request; verify no source response is invented.
    response=page.context.request.get(BASE+"/api/v1/weather/solar?date=2025-01-01&period=month",timeout=30000)
    check(response.status==200,"resource HTTP")
    resource=response.json()
    if resource["state"]=="available":
        selected=resource["summary"]["selected"]
        check(sum(selected["source_hours"].values())==selected["hours"],"source coverage accounting")
    response=page.context.request.get(BASE+"/api/v1/weather/pv-forecast/accuracy?date=2026-12-13&period=day&days=7",timeout=30000)
    check(response.status==200,"accuracy HTTP")
    a=response.json();d=a["history_diagnostics"];light=a["site"]["daylight"]
    if light["completed_hours"] is not None:
        check(light["matched_hours"]+sum(light["excluded"].values())==light["completed_hours"],"daylight rejection accounting")
    emit("WEATHER_EXPORT",status="verified",nasa=report["state"],resource=resource["state"])
    emit("PV_ACCURACY_EVIDENCE",history_state=a["history_state"],capacity_slots=d["absolute_capacity_slots"],snapshot_count=d["snapshot_count"],daylight=light)

if __name__=="__main__":
    main(accept)
