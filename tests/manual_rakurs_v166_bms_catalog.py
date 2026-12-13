"""Read-only acceptance of BMS evidence comparison and catalog inventory."""
from urllib.parse import urlsplit
from manual_rakurs_v173_derived import BASE, check, emit, main

def accept(page,_responses):
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/bms/cells",timeout=30000) as captured:
        page.goto(BASE+"/#/battery")
    check(captured.value.status==200,"BMS archive HTTP")
    archive=captured.value.json()
    page.locator(".battery-tabs").get_by_role("button",name="BMS",exact=True).click()
    comparisons=page.locator(".bms-comparison [data-comparison]")
    comparisons.first.wait_for()
    check(comparisons.count()==3,"comparison inventory")
    for i in range(3):
        row=comparisons.nth(i)
        state=row.get_attribute("data-state")
        check(state in ("aligned","missing","different_time"),"comparison state")
        check(("Δ BMS" in row.inner_text())==(state=="aligned"),"comparison delta")
    inventory=page.locator(".bms-catalog-inventory")
    check(int(inventory.get_attribute("data-catalog"))==archive["catalog_count"],"group inventory")
    check(int(inventory.get_attribute("data-observed"))==archive["observed"],"group observed")
    check(int(inventory.get_attribute("data-valid"))==len(archive["values"]),"group valid")
    emit("BMS_COMPARISONS",states=comparisons.evaluate_all("els=>Object.fromEntries(els.map(e=>[e.dataset.comparison,e.dataset.state]))"),
         groups_catalog=archive["catalog_count"],groups_observed=archive["observed"],module_identity_verified=False)
    page.locator(".battery-tabs").get_by_role("button",name="Усі параметри",exact=True).click()
    stats=page.locator(".battery-catalog-coverage")
    stats.wait_for()
    states=("recorded","stale","missing","excluded","not_checked")
    counts={k:int(stats.evaluate("(e,k)=>e.dataset[k]",k)) for k in states}
    total=int(stats.get_attribute("data-total"))
    check(total==sum(counts.values())==page.locator(".product-metric-catalog .metric").count(),"catalog counts")
    picker=page.get_by_label("Доступність параметрів АКБ")
    for k,n in counts.items():
        picker.select_option(k)
        visible=page.locator(".product-metric-catalog .metric:visible")
        check(visible.count()==min(40,n),"filter count "+k)
        check(page.locator(f".product-metric-catalog .metric:visible:not([data-availability='{k}'])").count()==0,"filter "+k)
    picker.select_option("")
    emit("BATTERY_CATALOG",total=total,states=counts,physical_verified=False)
    page.locator(".battery-tabs").get_by_role("button",name="Планування заряду",exact=True).click()
    page.locator(".battery-night-plan > summary").click()
    check("не прогноз SOC на майбутню дату" in page.locator(".battery-night-plan").inner_text(),"scenario basis")

if __name__=="__main__":
    main(accept)
