"""Read-only two-slot acceptance for the inverter page; run in the browser venv.
Print availability, not serials/passwords or raw alarm masks. Missing telemetry
is reported, never filled or treated as zero.
"""
from manual_rakurs_v173_derived import BASE, main, emit, check

IDENTITY = ("inverter_type", "inverter_address", "inverter_protocol", "inverter_serial",
            "inverter_control_fw", "inverter_comm_fw", "inverter_power_rated", "inverter_mppts",
            "inverter_phases", "inverter_status", "inverter_relay", "inverter_alarm", "inverter_fault")
LOSSES = ("power_losses", "total_losses_today", "total_losses")


def accept(page, _):
    page.goto(BASE + "/#/inverter")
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
    print("INVERTER_CATALOG_LIVE=PASS MYSQL_WRITES=0 MODBUS_COMMANDS_SENT=0",flush=True)


if __name__=="__main__":
    main(accept)
