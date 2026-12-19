"""Read-only two-slot acceptance for the inverter page; run in the browser venv.
Print availability, not serials/passwords or raw alarm masks. Missing telemetry
is reported, never filled or treated as zero.
"""
from manual_rakurs_v173_derived import BASE, main, emit, check

IDENTITY = ("inverter_type", "inverter_address", "inverter_protocol", "inverter_serial",
            "inverter_control_fw", "inverter_comm_fw", "inverter_power_rated", "inverter_mppts",
            "inverter_phases", "inverter_status", "inverter_relay", "inverter_alarm", "inverter_fault")
LOSSES = ("power_losses", "total_losses_today", "total_losses")
LOSS_FIELDS = {"p3_0195": "power_losses", "p3_0142": "total_losses_today", "p3_0143": "total_losses"}


def accept(page, _):
    page.goto(BASE + "/#/inverter")
    problems = []
    for slot in (1, 2):
        page.locator("#device-select").select_option("deye_inverter_" + str(slot))
        page.wait_for_function("""slot=>document.querySelector('.phase-summary')?.dataset.sourceSlot===String(slot)
            &&document.querySelector('.product-metric-catalog [data-signal-key=inverter_serial]')!==null""", arg=slot)
        rows=page.locator(".product-metric-catalog .metric").evaluate_all("""els=>els.map(e=>({
          key:e.dataset.signalKey,availability:e.dataset.availability,diagnostic:e.dataset.diagnosticState||null,
          filled:e.querySelector('.number')?.textContent!=='—'
        }))""")
        records={r["key"]:r for r in rows}
        check(all(k in records for k in IDENTITY+LOSSES),f"slot {slot} missing catalog rows")
        for k in IDENTITY:
            r=records[k]
            if r["diagnostic"] in ("fresh","archived"):
                check(r["filled"],f"slot {slot} accepted archive value not rendered: {k}")
        for k in LOSSES:
            r=records[k]
            if r["availability"] in ("missing","not_checked","excluded"):
                check(not r["filled"],f"slot {slot} unconfirmed loss shown: {k}")
        emit("INVERTER_CATALOG",slot=slot,total=len(rows),filled=sum(r["filled"] for r in rows),
             unfilled=[r for r in rows if not r["filled"]],
             diagnostic={k:records[k]["diagnostic"] for k in IDENTITY})
        chart=page.locator(".product-equipment-history")
        page.wait_for_function("""()=>["available","empty","error"].includes(
            document.querySelector('.product-equipment-history')?.dataset.historyState)""",timeout=60000)
        state=chart.get_attribute("data-history-state")
        rendered=int(chart.get_attribute("data-history-points") or 0)
        device="deye_inverter_"+str(slot)
        # Compare rendered compact history against the separately requested full
        # read-only wire form. No telemetry values, serials or fault masks emitted.
        history=page.evaluate("""async device=>{
            const q=new URLSearchParams({key:"inverter_temperature",hours:"24",anchor:"latest",
                resolution:"auto",format:"full",device});
            const started=performance.now();
            const r=await fetch("/api/v1/history?"+q,{cache:"no-store"});
            const timing={elapsed_ms:Math.round(performance.now()-started),
                server_timing:r.headers.get("Server-Timing")};
            if(!r.ok)return {http:r.status,...timing};
            const j=await r.json(),points=j.points||[],counts={};
            for(const p of points)counts[p.quality||"unknown"]=(counts[p.quality||"unknown"]||0)+1;
            return {http:r.status,...timing,source:j.data_source,signal:j.signal?.signal_key||null,
                start:j.start,end:j.end,resolution:j.resolution,sample_count:j.sample_count,
                returned:points.length,quality:counts,usable:points.filter(p=>["good","valid"].includes(p.quality)
                && p.value_decimal!==null&&p.value_decimal!==""&&Number.isFinite(Number(p.value_decimal))
                && Number.isFinite(Date.parse(p.observed_at_utc))).length};
        }""",device)
        if state=="available":
            graph=chart.locator(".product-echarts").first
            graph.scroll_into_view_if_needed()
            page.wait_for_function("document.querySelector('.product-equipment-history .product-echarts')?.dataset.engine==='echarts'",timeout=20000)
        emit("INVERTER_HISTORY",slot=slot,state=state,rendered=rendered,mode=chart.get_attribute("data-history-mode"),archive=history)
        if state!="available" or not rendered or history.get("http")!=200 or not history.get("usable"):
            problems.append(f"slot {slot}: history not proven")
        inventory=page.evaluate("""async device=>{
            const r=await fetch("/api/v1/modbus-fields?device="+encodeURIComponent(device),{cache:"no-store"});
            if(!r.ok)return {http:r.status,fields:[]};
            const j=await r.json(),keys=new Set(["p3_0195","p3_0142","p3_0143"]);
            return {http:r.status,device_key:j.device_key,slot:j.slot_no,source:j.data_source,
                fields:(j.fields||[]).filter(x=>keys.has(x.field_key)).map(x=>({
                    field_key:x.field_key,coverage:x.coverage_state,reason:x.missing_reason||null,
                    binding_active:!!x.binding_active,physical_verified:!!x.physical_verified
                }))};
        }""",device)
        emit("INVERTER_LOSS_EVIDENCE",slot=slot,**{k:v for k,v in inventory.items() if k!="slot"},
             candidate_signals=LOSS_FIELDS)
        if inventory.get("http")!=200 or inventory.get("device_key")!=device or len(inventory["fields"])!=3:
            problems.append(f"slot {slot}: loss inventory not proven")
    # Route smoke uses one authenticated session; the detailed regressions run in
    # CI. No configuration controls, import/export or Modbus operations.
    for route,selector in (("parallel",".pair-comparison"),("pv",".solar-tabs"),
                           ("battery",".battery-tabs"),("grid",".phase-summary"),
                           ("load",".phase-summary")):
        page.goto(BASE+"/#/"+route)
        page.wait_for_function("(route)=>document.body.dataset.route===route",arg=route)
        page.locator(selector).wait_for(state="attached",timeout=60000)
        fits=page.evaluate("document.documentElement.scrollWidth<=innerWidth+2")
        emit("EQUIPMENT_ROUTE",route=route,layout_fits=fits)
        if not fits:
            problems.append(f"{route}: horizontal overflow")
    print("INVERTER_CATALOG_LIVE="+("INCOMPLETE" if problems else "PASS")+" MYSQL_WRITES=0 MODBUS_COMMANDS_SENT=0",flush=True)
    check(not problems,"; ".join(problems))


if __name__=="__main__":
    main(accept)
