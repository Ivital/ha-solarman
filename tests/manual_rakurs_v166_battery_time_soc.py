"""One authenticated read of the new paired-day contract and browser parity."""
from decimal import Decimal as D
from urllib.parse import urlsplit
import json
from manual_rakurs_v173_derived import BASE, check, emit, main, num
from manual_rakurs_v166_battery import displayed

DAY="2026-12-12"
EPS=D("1e-8")

def verify(data):
    w=data["time_statistics"]
    check(data["day"]==DAY and data["data_source"]=="mysql" and data["physical_verified"] is False
          and w["method"]=="paired_cycle_linear_time_v1" and w["physical_verified"] is False
          and w["anchor"]=="later_branch_capture" and w["max_gap_seconds"]==45,"scope")
    expected=num(w["expected_seconds"])
    check(expected==86400,"calendar")
    for k,r in w["statistics"].items():
        check(num(r["covered_seconds"])+num(r["excluded_seconds"])==expected,"coverage "+k)
        if num(r["covered_seconds"])>0:
            check(num(data["stats"][k]["low"])-EPS<=num(r["mean"])<=num(data["stats"][k]["high"])+EPS,"range "+k)
        else:check(r["mean"] is None,"missing "+k)
    soc=w["soc"]
    check(soc["source"]=="master_p3_0155" and soc["physical_efficiency_verified"] is False,"soc source")
    covered=num(soc["covered_seconds"])
    check(covered+num(soc["excluded_seconds"])==expected,"SOC coverage")
    check(covered>0 and abs(sum(num(b["seconds"]) for b in soc["bands"])-covered)<EPS,"SOC bands")
    check(0<=num(soc["mean"])<=100,"SOC mean")
    for c in soc["cycles"]:
        check(c["start"]<c["end"] and c["start_soc"]==c["end_soc"] and num(c["depth_pp"])>=5,"cycle bounds")
        if num(c["charge_kwh"])>0 and num(c["discharge_kwh"])>0:
            check(abs(num(c["discharge_to_charge_pct"])-100*num(c["discharge_kwh"])/num(c["charge_kwh"]))<EPS,"cycle ratio")
        else:check(c["discharge_to_charge_pct"] is None,"missing ratio")
    return w

def accept(page,_responses):
    page.goto(BASE+"/#/battery")
    page.locator(".battery-tabs").get_by_role("button",name="Енергетика",exact=True).click()
    box=page.locator(".battery-paired-day")
    box.locator("summary").click()
    box.locator("input[type=date]").fill(DAY)
    check(page.locator(".battery-energy-analytics input[type=date]").input_value()==DAY,"shared day")
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/battery/paired-day",timeout=30000) as response:
        box.get_by_role("button",name="Звірити виміри").click()
    check(response.value.status==200,"HTTP")
    data=response.value.json()
    w=verify(data)
    panel=box.locator(".battery-time-statistics")
    panel.wait_for()
    for k,r in w["statistics"].items():
        cells=panel.locator(f'[data-time-metric="{k}"] td').all_text_contents()
        check(len(cells)==4,"DOM rows")
        if r["mean"] is None:check(cells[1]=="—","DOM missing")
        else:check(abs(num("".join(cells[1].split()).replace(",",".").replace("−","-"))-num(r["mean"]))<=D(".000501"),"DOM mean")
    for b in w["soc"]["bands"]:
        shown=panel.locator(f'[data-soc-band="{b["low"]}"] strong').inner_text()
        check(abs(displayed(shown,"год")-num(b["seconds"])/3600)<=D(".000501"),"DOM band")
    with page.expect_download() as save:panel.get_by_role("button",name="Експорт JSON",exact=True).click()
    try:check(json.loads(save.value.path().read_text())["report"]["time_statistics"]==w,"JSON")
    finally:save.value.delete()
    emit("BATTERY_TIME_SOC",day=DAY,coverage_seconds=w["soc"]["covered_seconds"],soc_mean=w["soc"]["mean"],
         bands=w["soc"]["bands"],closed_candidates=len(w["soc"]["cycles"]),physical_verified=False)

if __name__=="__main__":
    main(accept)
