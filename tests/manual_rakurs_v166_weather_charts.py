"""Targeted live weather charts: exact archive intervals, units, nulls and linked controls."""
from datetime import datetime
from math import isclose
from urllib.parse import parse_qs, urlsplit
from manual_rakurs_v173_derived import BASE, check, emit, main

DAY = "2025-07-01"
NASA = {
    "ghi_wh_m2": [("ghi_wh_m2", .001), ("clear_wh_m2", .001)],
    "temperature_c": [("temperature_c", 1)],
    "humidity_pct": [("humidity_pct", 1)],
    "wind_ms": [("wind_ms", 1)],
    "precipitation_mm": [("precipitation_mm", 1)],
}
CAMS = {
    "cams_ghi": [("nasa", "ghi_wh_m2"), ("cams", "ghi_wh_m2"), ("selected", "ghi_wh_m2")],
    "cams_clear": [("nasa", "clear_wh_m2"), ("cams", "clear_wh_m2")],
    "cams_components": [("components", k) for k in ("bhi_wh_m2", "dhi_wh_m2", "bni_wh_m2")],
}


def verify(page, nasa):
    box = page.locator(".product-weather-history" if nasa else ".product-cams-history")
    endpoint = "/api/v1/weather/history" if nasa else "/api/v1/weather/solar"
    box.locator("select").first.evaluate("(e)=>{e.value='day'}")
    box.locator("input[type=date]").first.evaluate("(e,v)=>{e.value=v}", DAY)

    def match(response):
        u = urlsplit(response.url)
        q = parse_qs(u.query)
        return u.path == endpoint and q.get("period") == ["day"] and q.get("date") == [DAY]

    with page.expect_response(match, timeout=60000) as captured:
        box.locator("summary").first.click()
    check(captured.value.status == 200, "weather HTTP")
    data = captured.value.json()
    check(data["state"] == "available", "archive unavailable")
    buckets = data["buckets"]
    origin = datetime.fromisoformat(buckets[0]["start"]).timestamp()
    domain = round((datetime.fromisoformat(buckets[-1]["end"]).timestamp()-origin)*1e6)
    xs = [round((datetime.fromisoformat(b["start"]).timestamp()-origin)*1e6) for b in buckets]
    graphs, points, nulls = [], 0, 0
    for key, fields in (NASA if nasa else CAMS).items():
        host = box.locator(f"[data-weather-chart='{key}'] .product-echarts[data-engine='echarts']")
        host.wait_for()
        graphs.append(host)
        option = host.locator(".product-echarts-canvas").evaluate("""el=>{
            const o=echarts.getInstanceByDom(el).getOption();
            return {min:o.xAxis[0].min,max:o.xAxis[0].max,scale:o.yAxis[0].scale,
                    series:o.series.filter(s=>s.id.startsWith('line-')).map(s=>({data:s.data,connect:s.connectNulls}))};
        }""")
        check(option["min"] == 0 and option["max"] == domain, key+" exact domain")
        check(option["scale"] == (key in ("temperature_c", "humidity_pct")), key+" axis")
        check(len(option["series"]) == len(fields), key+" series count")
        for spec, series in zip(fields, option["series"]):
            check(not series["connect"] and [p[0] for p in series["data"]] == xs, key+" coordinates/gaps")
            for b, point in zip(buckets, series["data"]):
                if nasa:
                    field, factor = spec
                    value = b.get(field)
                else:
                    source, field = spec
                    factor = .001
                    r = b["cams"] if source == "components" else b[source]
                    value = (r["components"].get(field) if r["hours"] == r["expected_hours"] else None) if source == "components" else r.get(field)
                if value is None:
                    check(point[1] is None, key+" null preserved")
                    nulls += 1
                else:
                    check(point[1] is not None and isclose(point[1],value*factor,rel_tol=1e-12,abs_tol=1e-12),key+" value")
                points += 1
    for key in ("Home","End"):
        graphs[0].press(key)
        stamp = graphs[0].get_attribute("data-stamp")
        want = buckets[0 if key == "Home" else -1]["start"]
        check(datetime.fromisoformat(stamp) == datetime.fromisoformat(want), "cursor interval")
        check(all(g.get_attribute("data-stamp")==stamp for g in graphs), "linked cursor")
    graphs[0].locator(".product-echarts-canvas").evaluate("el=>echarts.getInstanceByDom(el).dispatchAction({type:'dataZoom',start:25,end:75})")
    for g in graphs:
        z=g.locator(".product-echarts-canvas").evaluate("el=>{const z=echarts.getInstanceByDom(el).getOption().dataZoom[0];return [z.start,z.end]}")
        check(isclose(z[0],25,abs_tol=.001) and isclose(z[1],75,abs_tol=.001),"linked zoom")
    emit("WEATHER_CHARTS_PASS", kind="nasa" if nasa else "cams", date=DAY,
         charts=len(graphs), intervals=len(buckets), points=points, nulls=nulls, domain_us=domain)


def accept(page, _responses):
    page.goto(BASE + "/#/pv")
    tabs = page.locator(".solar-tabs")
    tabs.get_by_role("button", name="Погода", exact=True).click()
    verify(page, True)
    tabs.get_by_role("button", name="Сонячний ресурс", exact=True).click()
    verify(page, False)


if __name__ == "__main__":
    main(accept)
    print("RAKURS_V166_WEATHER_CHARTS=PASS G7=OPEN")
