"""Check one archived battery report, both methods and export without refetching."""
import json
from decimal import Decimal as D
from urllib.parse import urlsplit
from manual_rakurs_v166_battery import displayed
from manual_rakurs_v173_controls import micros
from manual_rakurs_v173_derived import BASE, check, emit, main, num

DAY = "2026-12-12"
EPS = D("1e-9")


def verify(data):
    check(data["date"]==DAY and data["period"]=="day" and data["counter_scope"]=="branch_gross_sum","day")
    net=data["battery_net_estimate"]
    view=net["comparison"]
    check(net["method"]=="battery_two_branch_net_v1" and view["method"]=="battery_common_hours_v1"
          and view["unit"]=="kWh" and view["physical_verified"] is False and view["same_snapshot"] is False,"scope")
    cursor=micros("2026-12-11T22:00:00Z")
    sums={key:D(0) for key in view["totals"] or {}}
    matched=exact=0
    for hour,row in zip(data["buckets"],view["hours"],strict=True):
        check(micros(hour["start"])==cursor==micros(row["start"]) and
              micros(hour["end"])==cursor+3600000000==micros(row["end"]),"UTC hour")
        cursor+=3600000000
        check(row["counter_state"]==hour["state"],"counter state")
        ok=hour["state"] in ("estimated","exact") and num(row["power_seconds"])==3600
        check(ok==(row["state"]=="matched"),"eligibility")
        if not ok:
            check(all(row[k] is None for k in sums),"energy in excluded hour")
            continue
        matched+=1
        exact+=int(hour["state"]=="exact")
        for k in sums:
            sums[k]+=num(row[k])
        for name in ("charge","discharge"):
            check(num(row["counter_"+name])==num(hour["energy"][name+"_kwh"]),"counter increment")
            check(abs(2*(num(row["gross_"+name])-num(row["net_"+name]))-
                      num(row["opposing_turnover"]))<EPS,"signed sum")
        delta=sum(num(row["counter_"+k])-num(row["gross_"+k]) for k in ("charge","discharge"))
        check(abs(delta-num(row["counter_minus_gross"]))<EPS,"gross comparison")
    check(cursor==micros("2026-12-12T22:00:00Z") and matched==view["matched"]>0 and
          exact==view["exact"] and matched-exact==view["estimated"] and view["excluded"]==24-matched,"coverage")
    check(all(abs(sums[k]-num(v))<EPS for k,v in view["totals"].items()),"hour sum")
    if matched==24:
        for prefix,source in (("gross","gross_branch"),("net","net")):
            check(abs(sums[prefix+"_charge"]+sums[prefix+"_discharge"]-num(net[source+"_throughput_kwh"]))<EPS,"daily integral")
    return {**{k:sums[k+"_charge"]+sums[k+"_discharge"] for k in ("counter","gross","net")},
            **{k:sums[k] for k in ("counter_minus_gross","opposing_turnover")}}


def accept(page,_responses):
    page.goto(BASE+"/#/battery")
    page.locator(".battery-tabs").get_by_role("button",name="Енергетика",exact=True).click()
    box=page.locator(".battery-energy-analytics")
    for selector,value in (("input[type=date]",DAY),("select","day")):
        box.locator(selector).first.evaluate("(el,v)=>{el.value=v;el.dispatchEvent(new Event('change'))}",value)
    reads=[]
    def capture(r):
        if urlsplit(r.url).path=="/api/v1/battery/analytics":
            reads.append(r)
    page.on("response",capture)
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/battery/analytics",timeout=30000) as response:
        box.locator("summary").first.click()
    check(response.value.status==200,"battery HTTP")
    data=response.value.json()
    result=verify(data)
    for k,v in result.items():
        text=box.locator(f'[data-turnover="{k}"] strong').inner_text()
        check(abs(displayed(text,"кВт·год")-v)<=D("0.000000501"),"DOM "+k)
    with page.expect_download() as save:
        box.get_by_role("button",name="Експорт JSON",exact=True).click()
    try:
        exported=json.loads(save.value.path().read_text())
        check(exported["report"]["battery_net_estimate"]["comparison"]==data["battery_net_estimate"]["comparison"],"JSON")
    finally:
        save.value.delete()
    view=data["battery_net_estimate"]["comparison"]
    check(len(reads)==1,"unexpected refetch")
    emit("BATTERY_COMMON_HOURS",day=DAY,matched=view["matched"],estimated=view["estimated"],
         exact=view["exact"],excluded=view["excluded"],kwh=result,physical_verified=False)


if __name__=="__main__":
    main(accept)
