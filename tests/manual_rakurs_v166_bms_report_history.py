"""Single authenticated browser acceptance of per-key coverage and report history."""
from urllib.parse import urlsplit,parse_qs
from manual_rakurs_v173_derived import BASE,check,emit,main

def accept(page,_responses):
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/bms/cells",timeout=30000) as capture:
        page.goto(BASE+"/#/battery")
    check(capture.value.status==200,"inventory HTTP")
    d=capture.value.json()
    inventory=d["inventory"]
    check(len(inventory)==d["catalog_count"],"inventory size")
    check(sum(x["state"]=="missing" for x in inventory.values())==d["without_sample"],"missing count")
    page.locator(".battery-tabs").get_by_role("button",name="Усі параметри",exact=True).click()
    stats=page.locator(".battery-catalog-coverage")
    stats.wait_for()
    rows=page.locator(".product-metric-catalog .metric")
    states=rows.evaluate_all("els=>Object.fromEntries(els.map(e=>[e.dataset.signalKey,e.dataset.availability]))")
    for k,r in inventory.items():
        if k in states and r["state"] in ("missing","excluded"):
            check(states[k]==r["state"],"catalog state "+k)
    overlap=sum(k in states for k in inventory)
    check(overlap>0,"no catalog overlap")
    mode=page.get_by_label("Режим каталогу АКБ")
    mode.select_option("operational")
    check(page.locator(".product-metric-catalog .metric:visible:not([data-availability='recorded'])").count()==0,"operational")
    mode.select_option("all")
    emit("BMS_EXACT_CATALOG",catalog=d["catalog_count"],without_sample=d["without_sample"],matched_keys=overlap,
         states={k:int(stats.evaluate("(e,k)=>e.dataset[k]",k)) for k in ("recorded","stale","missing","excluded","not_checked")})
    page.locator(".battery-tabs").get_by_role("button",name="BMS",exact=True).click()
    box=page.locator(".bms-report-history")
    box.locator("summary").click()
    box.get_by_label("Дата історії BMS").fill("2026-12-12")
    for field in ("p3_0122","p3_0123","p3_0161"):
        box.get_by_label("Архівний звіт BMS").select_option(field)
        with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/bms/report-history" and parse_qs(urlsplit(r.url).query).get("field")==[field],timeout=30000) as captured:
            box.get_by_role("button",name="Прочитати історію BMS").click()
        check(captured.value.status==200,"report HTTP "+field)
        report=captured.value.json()
        check(report["field"]==field and report["source_slot"]==1 and report["physical_meaning_verified"] is False,"scope")
        points=report["points"]
        valid=[p for p in points if p["value_decimal"] is not None]
        check(len(points)==report["observed"] and len(points)-len(valid)==report["rejected"],"counts")
        check(all(p["frame_id"] and p["poll_id"] and p["mapping_revision"] for p in valid),"provenance")
        check(all(p["frame_id"] is None for p in points if p["value_decimal"] is None),"gaps")
        if valid:box.locator(".bms-report-table").wait_for()
        else:box.get_by_text("Немає підтверджених звітів",exact=True).wait_for()
        emit("BMS_REPORT_HISTORY",field=field,observed=report["observed"],rejected=report["rejected"],
             valid=len(valid),truncated=report["truncated"],first=valid[0]["value_decimal"] if valid else None,
             last=valid[-1]["value_decimal"] if valid else None)

if __name__=="__main__":
    main(accept)
