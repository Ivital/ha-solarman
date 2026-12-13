"""One live read-only session for the migrated operational journal and group evidence."""
from urllib.parse import urlsplit
from manual_rakurs_v173_derived import BASE, check, emit, main


def accept(page,_responses):
    page.goto(BASE+"/#/events")
    box=page.locator(".product-alert-center")
    box.locator(".product-energy-row").first.wait_for(timeout=30000)
    journal=box.locator(".operational-incident-journal")
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/alerts/incidents",timeout=30000) as capture:
        journal.locator("summary").click()
    r=capture.value
    check(r.status==200,"incident HTTP")
    data=r.json()
    check(data["state"]=="available" and data["source"]=="local_operational_incidents","incident source")
    check(data["retrospective"] is False and data["physical_alarm_verified"] is False,"incident scope")
    ids=[e["id"] for e in data["events"]]
    check([int(i) for i in ids]==sorted(set(map(int,ids)),reverse=True),"incident order")
    check(all(int(i)<=int(data["snapshot"]) for i in ids),"snapshot limit")
    page.wait_for_function("""ids=>JSON.stringify([...document.querySelectorAll('[data-incident-id]')].map(e=>e.dataset.incidentId))===JSON.stringify(ids)""",arg=ids)
    if not ids:
        journal.get_by_text("За вибраними умовами переходів немає.",exact=True).wait_for()
    params={"snapshot":data["snapshot"],"limit":"50"}
    def fetch(params):
        return page.evaluate("""async p=>{const r=await fetch('/api/v1/alerts/incidents?'+new URLSearchParams(p),{cache:'no-store'});if(!r.ok)throw Error('incident HTTP '+r.status);return r.json()}""",params)
    check([e["id"] for e in fetch(params)["events"]]==ids,"stable snapshot")
    if data["has_more"]:
        second=fetch({**params,"before":data["next_before"]})
        check(second["snapshot"]==data["snapshot"] and all(int(e["id"])<int(ids[-1]) for e in second["events"]),"next incident page")
    emit("OPERATIONAL_JOURNAL_PASS",rows=len(ids),snapshot=data["snapshot"],next_page_exercised=data["has_more"],physical_alarm_verified=False)
    # Refresh from the same operational API and compare its six groups.
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/alerts",timeout=30000) as capture:
        box.get_by_role("button",name="Оновити стан",exact=True).click()
    check(capture.value.status==200,"monitor status HTTP")
    monitor=capture.value.json()
    check(monitor["state"]=="running" and monitor["telemetry_quality"]["state"]=="available","monitor quality")
    series=monitor["telemetry_quality"]["series"]
    groups=box.locator(".operational-telemetry-groups")
    groups.wait_for()
    groups.locator("summary").first.click()
    n=0
    for slot in (1,2):
        for group in ("core","gen","counters"):
            items=[s for s in series if s["slot"]==slot and s["group"]==group]
            if not items:
                continue
            known=[s for s in items if s["state"] in ("fresh","stale","missing")]
            fresh="active" if any(s["state"]!="fresh" for s in known) else "normal" if len(known)==len(items) else "unknown"
            cadence="active" if any(s["window_max_unobserved_seconds"]>s["limit_seconds"] for s in known) else "normal" if len(known)==len(items) else "unknown"
            row=groups.locator(f'.telemetry-group[data-slot="{slot}"][data-group="{group}"]')
            check(row.get_attribute("data-freshness")==fresh and row.get_attribute("data-cadence")==cadence,"group rule evidence")
            check(row.locator("[data-telemetry-key]").count()==len(items),"group inventory")
            n+=len(items)
    check(n==len(series),"series inventory")
    emit("TELEMETRY_GROUPS_PASS",groups=groups.locator(".telemetry-group").count(),series=n)


if __name__=="__main__":
    main(accept)
    print("RAKURS_V166_OPERATIONAL_INCIDENTS=PASS G7=OPEN")
