"""Read the battery tab in an ephemeral authenticated browser. No control requests."""
from decimal import Decimal as D
from urllib.parse import parse_qs, urlsplit
from manual_rakurs_v173_derived import BASE, check, emit, num, main


def displayed(text, unit):
    check(text.endswith(unit), "units")
    return num("".join(text[:-len(unit)].split()).replace(",",".").replace("−","-"))


def battery(page, responses, *, include_day=True):
    page.goto(BASE+"/#/battery")
    tabs=page.locator(".battery-tabs")
    tabs.get_by_role("button", name="Планування заряду",exact=True).click()
    estimate=page.locator(".product-battery-estimate")
    estimate.locator("summary").click()
    # Temporary test values, independent of the installed module count.
    fields=estimate.locator("input")
    fields.nth(0).fill("20")
    fields.nth(1).fill("20")
    page.wait_for_function("()=>!!document.querySelector('.product-battery-estimate')?.dataset.batch")
    batch, energy, duration=estimate.evaluate("""el=>[el.dataset.batch,
      ...[...el.querySelectorAll('.product-phase-card strong')].slice(0,2).map(x=>x.textContent)]""")
    for response in reversed(list(responses)):
        if parse_qs(urlsplit(response.url).query).get("site")!=["1"]:
            continue
        data=response.json()
        pair=data.get("paired_snapshot") or {}
        if pair.get("batch_id")==batch:
            break
    else:
        raise ValueError("matching battery snapshot unavailable")
    check(pair["wire_verified"] and pair["state"]=="available" and pair["capture_layout"]=="wide_v100","pair")
    watts=[]
    for idx,device in enumerate(pair["devices"]):
        power=device["fields"]["p3_0156"]
        soc=device["fields"]["p3_0155"]
        check(device["device_id"]==idx+1 and power["unit"]=="W" and soc["unit"]=="%" and
              power["frame_id"]==soc["frame_id"]==pair["frame_ids"][idx] and
              power["observed_at_utc"]==soc["observed_at_utc"],"source mismatch")
        watts.append(num(power["value"]))
    check(len(watts)==2,"missing branch")
    kw=sum(watts)/1000
    master=num(pair["devices"][0]["fields"]["p3_0155"]["value"])
    dc=max(D(0),master-20)*20/100
    check(abs(displayed(energy,"кВт·год")-dc)<=D(".005"),"DC energy")
    if kw>0:
        check(duration=="< 0,01 год" if 0<dc/kw<D(".01") else
              abs(displayed(duration,"год")-dc/kw)<=D(".005"),"runtime")
    else:
        check(duration==("Триває заряд" if kw<0 else "Нульова сумарна потужність"),"flow")
    plan=page.locator(".battery-night-plan input[type=number]")
    check(plan.nth(0).input_value()=="20" and plan.nth(2).input_value()=="20","shared inputs")
    emit("BATTERY_PAIR",batch=batch,watts=watts,soc=master,net_kw=kw,
         test_capacity_kwh=20,test_reserve_pct=20,dc_kwh=dc,duration=duration,physical_verified=False)
    if include_day:battery_day(page)


def battery_day(page):
    tabs=page.locator(".battery-tabs")
    tabs.get_by_role("button", name="Енергетика",exact=True).click()
    analytics=page.locator(".battery-energy-analytics")
    check(analytics.locator("input[type=number]").input_value()=="20","analytics capacity")
    # Select the period before opening to avoid a redundant monthly request.
    analytics.locator("select").first.evaluate("el=>{el.value='day';el.dispatchEvent(new Event('change'))}")
    def selected(r):
        u=urlsplit(r.url)
        return u.path=="/api/v1/battery/analytics" and parse_qs(u.query).get("net")==["battery-v1"]
    with page.expect_response(selected) as caught:
        analytics.locator("summary").first.click()
    report=caught.value.json()
    net=report.get("battery_net_estimate") or {}
    check(net.get("state")=="estimated" and net["method"]=="battery_two_branch_net_v1","daily battery support")
    covered=num(net["covered_seconds"])
    gross=num(net["gross_branch_throughput_kwh"])
    total=num(net["net_throughput_kwh"])
    check(covered>0 and abs(sum(map(num,net["active_seconds"].values()))-covered)<D(".000001"),"durations")
    check(abs(gross-total-num(net["opposing_flow_turnover_kwh"]))<D(".000001") and
          abs(total-num(net["net_charge_kwh"])-num(net["net_discharge_kwh"]))<D(".000001"),"turnover")
    analytics.get_by_text("Спільна АКБ · оцінка за потужністю двох Deye",exact=True).wait_for()
    emit("BATTERY_DAY",date=report["date"],gross_kwh=gross,net_kwh=total,coverage_pct=net["coverage_pct"],
         durations=net["active_seconds"],excluded_seconds=net["excluded_seconds"])


if __name__=="__main__":
    main(battery)
