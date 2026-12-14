"""Authenticated read-only live verification. Run on Debian in the browser venv."""
import getpass
import json
import re
import sys
from decimal import Decimal as D
from urllib.parse import urlsplit, parse_qs

BASE = "https://rakurs.zakryttya.org.ua"
API = "/api/v1/parallel/snapshot"
TRACKERS = {(1, 1), (1, 2), (2, 1)}


def emit(key, **report):
    print(key, json.dumps(report, ensure_ascii=False, default=str), flush=True)


def num(value):
    n = D(str(value))
    if not n.is_finite():
        raise ValueError("Nonfinite reading")
    return n


def check(test, label):
    if not test:
        raise ValueError(label)


def validate(data, site=False):
    p = data["paired_snapshot"]
    check(data["data_source"] == "mysql" and p["state"] == "available" and
          p["wire_verified"] is True and p["capture_layout"] == "wide_v100" and
          p["core_state"] == "available" and len(set(p["frame_ids"])) == 4, "wide core unavailable")
    devices = {d["slot_no"]: d for d in data["devices"]}
    fields = {d["device_id"]: d["fields"] for d in p["devices"]}
    balance = p["topology_balance"]
    check(balance["generator_source"] == "master_only" and balance["physical_verified"] is False
          and balance["sign_verified"] is False, "source claims")

    def value(slot, n, unit="W"):
        key = f"p3_{n:04d}"
        row = fields[slot][key]
        stamp = balance["first_at" if slot == 1 else "at"]
        check(row["unit"] == unit and row["frame_id"] == p["frame_ids"][slot-1] and
              row["observed_at_utc"] == stamp and re.fullmatch("[0-9a-f]{64}", row["mapping_revision"]),
              f"slot {slot} {key} unit/frame/time/revision")
        return num(row["value"])

    totals = dict.fromkeys(["pv_power", "load_power", "battery_power", "grid_power"], D(0))
    for slot in (1, 2):
        grid = [n for n in (168, 184) if fields[slot].get(f"p3_{n:04d}", {}).get("signal_key") == "grid_power"]
        check(len(grid) == 1, f"slot {slot} native grid ambiguous")
        for name, n in (("pv_power",220), ("load_power",211), ("battery_power",156),
                        ("grid_power",grid[0]), ("battery_soc",155)):
            expected = value(slot,n,"%" if n==155 else "W") / (1 if n==155 else 1000)
            r = devices[slot]["values"][name]
            f = fields[slot][f"p3_{n:04d}"]
            check(r["paired_batch_id"] == p["batch_id"] and r["observed_at_utc"] == f["observed_at_utc"]
                  and r["frame_id"] == f["frame_id"] and r["mapping_revision"] == f["mapping_revision"]
                  and num(r["value_decimal"]) == expected, f"slot {slot} core {name}")
            if name in totals:
                totals[name] += expected
    totals["generator_power"] = value(1,219)/1000
    for scenario in ("native","master_ct"):
        values = totals.copy()
        if scenario == "master_ct":
            values["grid_power"] = value(1,179)/1000
        actual = balance["scenarios"][scenario]
        check(actual["state"] == "available", scenario)
        for key, expected in values.items():
            check(num(actual["totals"][key]) == expected, scenario+" "+key)
        signed = [values[k] for k in ("grid_power","battery_power","generator_power")]
        incoming = values["pv_power"] + sum(x for x in signed if x > 0)
        outgoing = values["load_power"] - sum(x for x in signed if x < 0)
        threshold = max(D("0.2"), max(incoming, outgoing)/20)
        expected = dict(incoming=incoming,outgoing=outgoing,residual=incoming-outgoing,threshold=threshold)
        for key, want in expected.items():
            check(num(actual[key]) == want, scenario+" "+key)
        check(actual["review"] == (abs(incoming-outgoing)>threshold), scenario+" review")
    extras = [value(1,153,"°C"), value(1,196,"Hz"), value(2,196,"Hz")]
    tracks = {}
    for slot, n in sorted(TRACKERS):
        tracks[slot,n] = (value(slot,220+n),value(slot,223+2*n,"V"),value(slot,224+2*n,"A"))
    if site:
        s = data["site_measurement"]
        check(s["batch_id"]==p["batch_id"] and s["balance"]==balance, "site batch mismatch")
        check({(r["slot"],r["mppt"]) for r in s["trackers"]}==TRACKERS and len(s["trackers"])==3,
              "installed tracker inventory")
        for r in s["trackers"]:
            power,volts,amps = tracks[r["slot"],r["mppt"]]
            check(r["same_frame"] is True and num(r["p_minus_ui_w"])==power-volts*amps,
                  "MPPT P-U*I mismatch")
        for r in s["pv_reconciliation"]:
            slot = r["slot"]
            total = sum(v[0] for (d,n),v in tracks.items() if d==slot)
            check(num(r["mppt_sum_w"])==total and num(r["reported_minus_mppt_sum_w"])==value(slot,220)-total,
                  "PV reconciliation")
        phases = {"internal_ct":165, "external_ct":176, "grid":181, "output":191,
                  "ups":197, "load_consumption":208, "generator":216}
        for device in s["devices"]:
            slot = device["slot"]
            for name,start in phases.items():
                report = device["groups"][name]
                parts = [value(slot, start+i) for i in range(3)]
                check(report["same_frame"] is True and num(report["phase_sum_w"])==sum(parts) and
                      num(report["phase_residual_w"])==value(slot,start+3)-sum(parts)
                      and report["simultaneous_opposite_directions"]==(min(parts)<0<max(parts)),
                      f"slot {slot} phases {name}")
        check(num(p["battery"]["power_w"])==totals["battery_power"]*1000 and
              num(p["battery"]["current_a"])==sum(value(slot,160,"A") for slot in (1,2)),
              "battery sums")
    emit("SITE_API" if site else "OVERVIEW_API", batch=p["batch_id"], totals_kw=totals,
         battery_temperature=extras[0], output_hz=extras[1:], mppt=len(tracks), span_s=p["core_span_seconds"])
    return totals, tracks


DOM = """() => {
 const root=document.querySelector('.rv7-frame-balance');
 const all=(e,q)=>Array.from(e.querySelectorAll(q));
 const entries=(e,q,k,v)=>Object.fromEntries(all(e,q).map(el=>[el.dataset[k],v(el)]));
 return {batch:root.dataset.batchId,review:root.dataset.review,
   metrics:all(root,'.rv7-frame-value strong').map(e=>{
     const clone=e.cloneNode(true);clone.querySelector('.rv7-residual-percent')?.remove();return clone.textContent;
   }),
   kpi:entries(document,'.rv7-monitor-kpi','kpi',e=>e.querySelector('strong').textContent),
   screens:all(document,'.rv7-diagram.rv7-monitor').map(svg=>({
     mode:svg.classList.contains('rv7-mobile')?'mobile':'desktop',
     flow:entries(svg,'[data-flow]','flow',e=>e.dataset.flowKw??null),
     trackers:all(svg,'[data-pv-tracker]').map(e=>e.dataset.pvTracker).sort(),
     office:svg.querySelector('[data-node="load"] .rv7-monitor-label')?.textContent,
     gridExchange:svg.querySelector('[data-node="grid"]')?.dataset.exchangeState
   }))};
}"""


def check_dom(dom, data):
    totals, tracks = validate(data)
    p = data["paired_snapshot"]
    def displayed(text, unit="кВт"):
        check(text.endswith(unit), "display unit "+unit)
        return num("".join(text[:-len(unit)].split()).replace(",",".").replace("−","-"))
    native = p["topology_balance"]["scenarios"]["native"]
    check(dom["batch"]==p["batch_id"] and dom["review"]==str(native["review"]).lower(), "UI batch or review")
    check([displayed(v) for v in dom["metrics"]]==[num(native[k]) for k in ("incoming","outgoing","residual")],
          "UI balance values")
    check(set(dom["kpi"]) == {"pv","load","battery","grid","generator"}, "five KPI inventory")
    for key in ("pv","load","generator"):
        check(displayed(dom["kpi"][key]) == totals[key+"_power"], "KPI "+key)
    exchanges = {d["gridExchange"] for d in dom["screens"]}
    check(len(exchanges)==1, "grid exchange variant mismatch")
    grid = totals["grid_power"]
    if exchanges <= {"import","export","idle"}:
        grid = abs(grid)
    check(displayed(dom["kpi"]["grid"]) == grid, "KPI grid")
    check(displayed(dom["kpi"]["battery"],"%")==num(p["devices"][0]["fields"]["p3_0155"]["value"]), "SOC MASTER")
    check(sorted(d["mode"] for d in dom["screens"])==["desktop","mobile"], "diagram variants")
    for d in dom["screens"]:
        check(d["office"]=="Офіс" and d["trackers"]==sorted(f"{i}-{n}" for i,n in TRACKERS), "diagram topology")
        for key in ("load","battery","grid","generator"):
            check(num(d["flow"][key])==totals[key+"_power"], d["mode"]+" "+key)
        for (i,n),v in tracks.items():
            check(num(d["flow"][f"pv{i}-mppt{n}"])==v[0]/1000, f"MPPT {i}/{n} diagram")
    emit("OVERVIEW_DOM", batch=dom["batch"], variants=2, balance=True, kpi=5, flows_per_variant=7)


def main(after_login=None):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw, open("/dev/tty") as tty:
        browser = pw.chromium.launch(headless=True,chromium_sandbox=True)
        context = browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",
                                      timezone_id="Europe/Kyiv",service_workers="block")
        page = context.new_page()
        page.set_default_timeout(20000)
        responses, blocked, errors = [], [], []
        login = True
        def guard(route):
            request = route.request
            url = urlsplit(request.url)
            if (url.scheme=="https" and url.netloc==urlsplit(BASE).netloc and
                (request.method in ("GET","HEAD") or
                 (login and request.method=="POST" and url.path=="/login"))):
                route.continue_()
            else:
                blocked.append(url.path)
                route.abort()
        def collect(response):
            url = urlsplit(response.url)
            if url.path==API and parse_qs(url.query).get("paired")==["1"] and response.status==200:
                responses.append(response)
        context.route("**/*",guard)
        page.on("response",collect)
        page.on("pageerror",lambda exc: errors.append(type(exc).__name__))
        try:
            page.goto(BASE+"/login")
            print("RAKURS username: ",end="",flush=True)
            page.locator("#username").fill(tty.readline().strip())
            page.locator("#password").fill(getpass.getpass("RAKURS password: "))
            page.locator("#mfa_code").fill(getpass.getpass("MFA code (Enter if disabled): ").strip())
            with page.expect_response(lambda r: urlsplit(r.url).path=="/login" and r.request.method=="POST") as auth:
                page.locator("form[action='/login'] button[type=submit]").click()
            login=False
            check(auth.value.status==303, "login failed")
            page.wait_for_url(BASE+"/")
            if after_login is not None:
                after_login(page,responses)
                check(not blocked and not errors,"unexpected requests or script errors")
                return
            page.locator('.rv7-frame-balance[data-batch-id][data-state="available"]').wait_for(state="attached")
            page.locator('.rv7-desktop [data-pv-tracker]').first.wait_for(state="attached")
            dom=page.evaluate(DOM)
            for response in reversed(list(responses)):
                data=response.json()
                if data.get("paired_snapshot",{}).get("batch_id")==dom["batch"]:
                    check_dom(dom,data)
                    break
            else:
                raise ValueError("No matching UI snapshot")
            site=context.request.get(BASE+API+"?paired=1&mppt=1&generator=1&site=1",max_redirects=0)
            check(site.status==200, "site HTTP "+str(site.status))
            validate(site.json(),site=True)
            check(not blocked and not errors,"unexpected requests or script errors")
            print("V173_DERIVED_LIVE=PASS G7=OPEN")
        finally:
            emit("BROWSER",blocked=len(blocked),errors=len(errors))
            context.close()
            browser.close()


if __name__=="__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
        print("V173_DERIVED_LIVE=INCOMPLETE",type(exc).__name__,str(exc)[:140])
        sys.exit(2)
