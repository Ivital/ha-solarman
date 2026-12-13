"""Live weather completion: risk screening, shared archive selection, annual CSV, real gaps."""
import csv
from datetime import datetime
from urllib.parse import parse_qs, urlsplit
from manual_rakurs_v173_derived import BASE, check, emit, main
from manual_rakurs_v166_cams_csv import equal, verify as verify_cams_csv

FIELDS = {"temperature_c":"degC","humidity_pct":"%","wind_ms":"m/s",
          "precipitation_mm":"mm","ghi_wh_m2":"Wh/m2","clear_wh_m2":"Wh/m2"}


def match(response, nasa, period, day):
    u = urlsplit(response.url)
    q = parse_qs(u.query)
    return (u.path == ("/api/v1/weather/history" if nasa else "/api/v1/weather/solar")
            and q.get("period") == [period] and q.get("date") == [day])


def data_from(response):
    check(response.status == 200, "weather HTTP")
    data = response.json()
    check(data["state"] == "available", "archive unavailable")
    return data


def open_nasa(page, box, period, day):
    if box.evaluate("(e)=>e.open"):
        box.locator("summary").first.click()
    box.locator("select").first.evaluate("(e,v)=>{e.value=v}", period)
    box.locator("input[type=date]").first.evaluate("(e,v)=>{e.value=v}", day)
    with page.expect_response(lambda r: match(r, True, period, day), timeout=60000) as capture:
        box.locator("summary").first.click()
    data = data_from(capture.value)
    box.locator(f"[data-weather-risk='{period}']").wait_for()
    return data


def check_risk(box, data):
    rows = box.locator("[data-risk-start]")
    check(rows.count() == len(data["buckets"]), "risk row inventory")
    counts = {key:dict(known=0,flagged=0,unknown=0) for key in ("ice","cold")}
    for i,b in enumerate(data["buckets"]):
        t,rh,p = (b.get(k) for k in ("temperature_c","humidity_pct","precipitation_mm"))
        ice = None if None in (t,rh,p) else t<=0 and (rh>=90 or p>0)
        cold = None if None in (t,p) else t<=1 and p>0
        row = rows.nth(i)
        check(row.get_attribute("data-risk-start") == b["start"], "risk timestamp")
        for key,value in (("ice",ice),("cold",cold)):
            expected = "unknown" if value is None else "possible" if value else "not_triggered"
            check(row.get_attribute("data-risk-"+key)==expected, "risk classification "+key)
            counts[key]["unknown" if value is None else "known"] += 1
            counts[key]["flagged"] += int(value is True)
    for key,c in counts.items():
        tile=box.locator(f"[data-risk-kind='{key}']")
        check(int(tile.get_attribute("data-risk-known"))==c["known"], "risk known")
        check(int(tile.get_attribute("data-risk-flagged"))==c["flagged"], "risk flagged")
    emit("WEATHER_RISK_PASS", hours=rows.count(), **counts,
         physical_icing_verified=False, physical_snow_verified=False)


def nasa_year(page, box, day):
    data=open_nasa(page,box,"year",day)
    check(len(data["buckets"])==12,"NASA annual bucket count")
    with page.expect_download(timeout=30000) as downloaded:
        box.get_by_role("button",name="Експорт CSV",exact=True).click()
    with downloaded.value.path().open(encoding="utf-8-sig",newline="") as stream:
        rows=list(csv.DictReader(stream))
    index={(r["start_utc"],r["field"]):r for r in rows}
    check(len(rows)==len(index)==72,"NASA annual CSV inventory")
    total_hours=0
    for b in data["buckets"]:
        hours=(datetime.fromisoformat(b["end"])-datetime.fromisoformat(b["start"])).total_seconds()/3600
        total_hours+=hours
        for field,unit in FIELDS.items():
            r=index[b["start"],field]
            for k,v in dict(period="year",selected_date=day,source="NASA POWER",
                            end_utc=b["end"],local_label=b["label"],unit=unit).items():
                check(r[k]==v,"NASA annual CSV "+k)
            for k,v in dict(expected_hours=hours,covered_hours=b["coverage"][field],
                            complete_value=b[field],available_value=b["available_values"][field]).items():
                check(equal(r[k],v),"NASA annual CSV "+k)
    check(total_hours==8760,"2025 calendar hours")
    emit("NASA_YEAR_CSV_PASS", rows=len(rows), intervals=12, expected_hours=total_hours)


def null_path(box, data, key, expected_values):
    g=box.locator(f"[data-weather-chart='{key}'] .product-echarts[data-engine='echarts']")
    g.wait_for()
    values=g.locator(".product-echarts-canvas").evaluate("""el=>echarts.getInstanceByDom(el).getOption().series.find(s=>s.id==='line-0').data""")
    check(len(values)==len(expected_values),"real gap coordinates")
    nulls=0
    for point,want in zip(values,expected_values):
        if want is None:
            check(point[1] is None,"missing value replaced")
            nulls+=1
    check(nulls>0,"real missing data required")
    check(expected_values[-1] is None,"last calendar interval must be missing")
    g.press("End")
    stamp=g.get_attribute("data-stamp")
    check(datetime.fromisoformat(stamp)==datetime.fromisoformat(data["buckets"][-1]["start"]),"null cursor shifted")
    peers=box.locator("[data-weather-chart] .product-echarts")
    check(all(p.get_attribute("data-stamp")==stamp for p in peers.all()),"null cursor not shared")
    emit("WEATHER_NULL_PASS", chart=key, intervals=len(values), nulls=nulls, cursor=stamp)


def accept(page,_responses):
    page.goto(BASE+"/#/pv")
    tabs=page.locator(".solar-tabs")
    tabs.get_by_role("button",name="Погода",exact=True).click()
    nasa=page.locator(".product-weather-history")
    cams=page.locator(".product-cams-history")
    day="2025-12-15"
    check_risk(nasa,open_nasa(page,nasa,"day",day))
    nasa_year(page,nasa,day)
    tabs.get_by_role("button",name="Сонячний ресурс",exact=True).click()
    check(cams.locator("select").first.input_value()=="year","shared period NASA to CAMS")
    check(cams.locator("input[type=date]").first.input_value()==day,"shared date NASA to CAMS")
    verify_cams_csv(page,"year",day)
    recent="2026-12-12"
    cams.locator("select").first.evaluate("(e)=>{e.value='month'}")
    with page.expect_response(lambda r: match(r,False,"month",recent),timeout=60000) as capture:
        cams.locator("input[type=date]").first.evaluate("(e,v)=>{e.value=v;e.dispatchEvent(new Event('change',{bubbles:true}))}",recent)
    data=data_from(capture.value)
    null_path(cams,data,"cams_ghi",[b["nasa"]["ghi_wh_m2"] for b in data["buckets"]])
    check(nasa.locator("select").first.input_value()=="month","shared period CAMS to NASA")
    check(nasa.locator("input[type=date]").first.input_value()==recent,"shared date CAMS to NASA")
    with page.expect_response(lambda r: match(r,True,"month",recent),timeout=60000) as capture:
        tabs.get_by_role("button",name="Погода",exact=True).click()
    data=data_from(capture.value)
    null_path(nasa,data,"wind_ms",[b["wind_ms"] for b in data["buckets"]])
    emit("WEATHER_CONTEXT_PASS",direction="both",period="month",date=recent)


if __name__=="__main__":
    main(accept)
    print("RAKURS_V166_WEATHER_COMPLETION=PASS G7=OPEN")
