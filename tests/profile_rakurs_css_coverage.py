#!/usr/bin/env python3
"""Inventory CSS exercised by Chromium across the fixture routes, not a deletion list.

Coverage is a lower bound. Unexercised rules may be required by responsive
breakpoints, errors, focus/hover, print, dialogs, or production-only data.
"""
import hashlib
import json
import threading
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import sync_playwright
import test_rakurs_v7_app_e2e as fixture

BUNDLE = "/static/rakurs-overview.bundle.css"
ROUTES = {
    "pv": ".solar-tabs .solar-tab",
    "battery": ".battery-history .battery-plots .product-timeseries",
    "grid": ".grid-pane-overview .product-metric-summary",
    "load": ".load-pane-overview .product-metric-summary",
    "inverter": ".inverter-pane-overview .product-metric-summary",
    "parallel": ".parallel-devices .parallel-device",
    "trends": ".trend-card .product-timeseries",
    "history": ".history-workspace .product-timeseries",
    "archive": ".history-workspace .product-timeseries",
    "events": ".events-list",
    "modbus": ".modbus-table tbody tr",
    "registers": ".register-row",
    "system": ".product-health",
    "settings": ".settings-panel",
}


def run():
    env = Environment(loader=FileSystemLoader(str(fixture.TEMPLATES)), autoescape=True)
    fixture.TEMPLATE = env.get_template("index.html")
    server = fixture.TestServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    bundle = (fixture.STATIC / BUNDLE.rsplit("/", 1)[-1]).read_bytes()
    source = bundle.decode("utf-8")
    units = len(source.encode("utf-16-le")) // 2
    observed, exercised, cases = set(), set(), []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                for width, height in [(390, 844), (1440, 900)]:
                    for theme in ("light", "dark"):
                        context = browser.new_context(viewport={"width": width, "height": height},
                                                      locale="uk-UA", reduced_motion="reduce")
                        context.add_init_script("localStorage.setItem('rakurs_theme'," + json.dumps(theme) + ")")
                        page = context.new_page()
                        cdp = context.new_cdp_session(page)
                        sheets = set()
                        def on_sheet(event):
                            header = event["header"]
                            if urlsplit(header.get("sourceURL", "")).path == BUNDLE:
                                sheets.add(header["styleSheetId"])
                        cdp.on("CSS.styleSheetAdded", on_sheet)
                        cdp.send("DOM.enable")
                        cdp.send("CSS.enable")
                        cdp.send("CSS.startRuleUsageTracking")
                        page.goto(base + "/", wait_until="load")
                        fixture.wait_rendered(page)
                        page.locator(".rv7-layout-settings summary").click()
                        page.locator(".rv7-layout-settings summary").click()
                        routes = ["overview"]
                        for route, selector in ROUTES.items():
                            page.evaluate("(route)=>location.hash='#/'+route", route)
                            page.wait_for_function("(route)=>document.body.dataset.route===route", arg=route)
                            page.wait_for_selector("#content " + selector, timeout=20000)
                            routes.append(route)
                            if route == "pv":
                                tabs = page.locator(".solar-tabs")
                                for label, pane, detail in (
                                    ("Погода", "weather", ".product-weather-history"),
                                    ("Сонячний ресурс", "resource", ".product-cams-history"),
                                    ("Оптимізація", "optimize", ".product-poa-history"),
                                    ("MPPT і параметри", "technical", None),
                                ):
                                    tabs.get_by_role("button", name=label, exact=True).click()
                                    active = page.locator(".solar-pane-" + pane)
                                    active.wait_for(state="visible")
                                    assert page.locator(".solar-pane:visible").count() == 1
                                    if detail:
                                        section = active.locator(detail)
                                        if section.get_attribute("open") is None:
                                            section.locator("summary").first.click()
                                        section.locator(".product-analytics-controls").first.wait_for(state="visible")
                                    else:
                                        active.locator(".product-metric-catalog .metric").first.wait_for(state="visible")
                                    page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
                                    routes.append("pv:" + pane)
                                tabs.get_by_role("button", name="Огляд", exact=True).click()
                            if route == "battery":
                                tabs = page.locator(".battery-tabs")
                                for label, pane, target in (
                                    ("Енергетика", "energy", ".battery-energy-analytics"),
                                    ("BMS", "bms", ".bms-summary"),
                                    ("Планування заряду", "planning", ".battery-night-plan"),
                                    ("Усі параметри", "technical", ".product-metric-catalog .metric"),
                                ):
                                    tabs.get_by_role("button", name=label, exact=True).click()
                                    active = page.locator(".battery-pane-" + pane)
                                    active.locator(target).first.wait_for(state="visible")
                                    assert page.locator(".battery-pane:visible").count() == 1
                                    if pane in {"energy","planning"}:
                                        section=active.locator(target)
                                        if section.get_attribute("open") is None:
                                            section.locator("summary").first.click()
                                        section.locator(".product-analytics-controls").first.wait_for(state="visible")
                                    page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
                                    routes.append("battery:" + pane)
                                tabs.get_by_role("button", name="Огляд і комірки", exact=True).click()
                            if route in {"grid","load","inverter","parallel","trends","system"}:
                                tabs=page.locator("."+route+"-tabs")
                                buttons=tabs.locator("button")
                                for index in range(1,buttons.count()):
                                    button=buttons.nth(index)
                                    pane_id=button.get_attribute("aria-controls")
                                    button.click()
                                    active=page.locator("#"+pane_id)
                                    active.wait_for(state="visible")
                                    assert page.locator("."+route+"-pane:visible").count()==1
                                    if route=="parallel":
                                        for detail in active.locator("details.product-analytics").all():
                                            if detail.get_attribute("open") is None:
                                                detail.locator("summary").first.click()
                                    if active.locator(".energy-month-heatmap").count():
                                        detail=active.locator(".energy-month-heatmap")
                                        if detail.get_attribute("open") is None:
                                            detail.locator("summary").first.click()
                                    if route=="trends" and pane_id.endswith("-energy"):
                                        profile=active.locator(".rakurs-energy-section")
                                        profile.scroll_into_view_if_needed()
                                        profile.locator(".rakurs-energy-coverage").wait_for(timeout=20000)
                                    if route=="trends" and pane_id.endswith("-comparison"):
                                        active.locator(".product-echarts[data-engine=echarts]").first.wait_for(timeout=20000)
                                    if active.locator(".product-metric-catalog").count():
                                        active.locator(".product-metric-catalog .metric").first.wait_for(state="visible")
                                    page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
                                    routes.append(route+":"+pane_id.split("-pane-",1)[-1])
                                buttons.first.click()
                        result = cdp.send("CSS.stopRuleUsageTracking")
                        assert sheets, "Bundle not observed by Chromium CSS domain"
                        case_observed, case_used = set(), set()
                        for row in result["ruleUsage"]:
                            if row["styleSheetId"] not in sheets:
                                continue
                            key = (row["startOffset"], row["endOffset"])
                            assert 0 <= key[0] < key[1] <= units
                            case_observed.add(key)
                            if row["used"]:
                                case_used.add(key)
                        assert case_used, "No exercised CSS rules reported"
                        observed.update(case_observed)
                        exercised.update(case_used)
                        cases.append({"viewport": [width, height], "theme": theme, "routes": routes,
                                      "reported_ranges": len(case_observed), "used_ranges": len(case_used)})
                        context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    report = {
        "bundle": BUNDLE, "sha256": hashlib.sha256(bundle).hexdigest(),
        "source_bytes": len(bundle), "offset_units": "UTF-16",
        "scope": "local fixture, normal scenario; not complete interaction coverage",
        "cases": cases, "reported_ranges": len(observed), "used_ranges": len(exercised),
        "used_offsets": sorted(exercised),
        "reported_but_not_exercised_offsets": sorted(observed - exercised),
        "warning": "Do not automatically remove unexercised rules; absence is not proof of dead CSS.",
    }
    output = fixture.OUT / "css-coverage.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"RAKURS_CSS_COVERAGE=PASS CASES={len(cases)} USED_RANGES={len(exercised)} FILE={output}")


if __name__ == "__main__":
    run()
