"""Check a single operator-selected diagnostics response, its tables and grouped events."""
from collections import Counter
from decimal import Decimal as D
from urllib.parse import parse_qs, urlsplit

from manual_rakurs_v173_controls import decimal, micros, require
from manual_rakurs_v173_derived import TRACKERS

PATH = "/api/v1/parallel/anomalies"
RULE = "mppt_power_residual"
SUM = "pv_sum_residual"


def verify_peak(peak, cutoff):
    p,u,i = [decimal(peak[k]) for k in ("power_kw","voltage_v","current_a")]
    require(min(p,u,i)>=0 and micros(peak["at"])<=micros(cutoff), "invalid peak or cutoff")
    watts = p*1000
    reference = max(watts,u*i)
    threshold = max(D("0.2"),reference/10000) if reference >= 100 else None
    require(decimal(peak["residual_kw"])*1000 == watts-u*i and decimal(peak["threshold_kw"]) == threshold,
            "incorrect P - UI or threshold")
    # Independent formulation in integer half-steps of 0.05 V and 0.05 A.
    gap = None
    if all(v==int(v) for v in (watts,u*10,i*10)):
        v20,a20 = int(u*20),int(i*20)
        lo = max(0,v20-1)*max(0,a20-1)
        hi = (v20+1)*(a20+1)
        gap = D(max(0,lo-int(watts)*400-200,int(watts)*400-200-hi))/400
    require(decimal(peak["rounding_gap_w"]) == gap, "rounding gap mismatch")


def verify(report):
    pv=report["pv_context"]
    screen=pv["mppt_screen"]
    require(report["sample_state"]=="available" and report["diagnostics_version"]=="context-v1"
            and report["physical_fault_verified"] is False and screen["physical_verified"] is False
            and pv["configured"] and screen["scope"]=="archived_signal_exact_timestamp"
            and screen["rounding_model"]=="nearest_1W_0.1V_0.1A" and decimal(screen["floor_kw"])==D(".1"),
            "sample limit, missing topology or unsupported scope")
    tracks=screen["trackers"]
    sums=screen["pv_sums"]
    require(len(tracks)==len(TRACKERS) and {(t["slot"],t["mppt"]) for t in tracks}==TRACKERS
            and len(sums)==2 and {t["slot"] for t in sums}=={1,2}, "wrong installed inputs")
    alerts=Counter()
    for e in report["events"]:
        if e["rule"] in (RULE,SUM):
            require(abs(decimal(e["value"]))>decimal(e["threshold"]) and e["count"]>0, "invalid grouped peak")
            alerts[e["slot"],e["signal_key"]]+=e["count"]
    for rule,group in ((RULE,tracks),(SUM,sums)):
        require(sum(t["screened"] for t in group)==report["evaluated"].get(rule,0), "check count "+rule)
        for t in group:
            slot=t["slot"]
            key=f"pv{t['mppt']}_power" if rule==RULE else "pv_power"
            require(0<=t["over_threshold"]==alerts.pop((slot,key),0)<=t["screened"]<=t["complete"]
                    and t["complete"]>0, "insufficient samples or event mismatch "+key)
            if rule==SUM:
                require(t["inputs"]==sorted(n for s,n in TRACKERS if s==slot), "inactive input in sum")
            else:
                require(t["outside_rounding"]+t["off_grid"]<=t["complete"]
                        and t["zero_power"]-t["zero_power_positive_current"] ==
                            t["zero_current"]-t["zero_current_positive_power"] >= 0, "invalid zero counts")
                verify_peak(t["peak"],report["as_of_utc"])
    require(not alerts,"events outside installed MPPT channels")
    return screen


def actions(page, record):
    box=page.locator(".parallel-anomalies")
    with page.expect_response(lambda r:urlsplit(r.url).path==PATH,timeout=20000) as caught:
        box.locator("summary").first.click()
    response=caught.value
    query=parse_qs(urlsplit(response.url).query)
    day=box.get_by_label("Дата діагностики аномалій").input_value()
    require(response.status==200 and query.get("date")==[day] and query.get("diagnostics")==["context-v1"],
            "wrong diagnostics request")
    report=response.json()
    require(report["date"]==day, "wrong diagnostics date")
    screen=verify(report)
    box.get_by_text("Покриття перевірок і пороги",exact=True).click()
    section=box.locator(".anomaly-mppt-screen")
    section.wait_for()
    def table(index):
        return section.locator("table").nth(index).locator("tbody tr").evaluate_all(
            "rows=>rows.map(r=>[...r.cells].map(c=>c.textContent))")
    tracks=screen["trackers"]
    sums=screen["pv_sums"]
    fields=("complete","partial","zero_power","zero_current","outside_rounding","off_grid","screened","over_threshold")
    require(table(0)==[[f"Deye №{t['slot']} / MPPT {t['mppt']}",*[str(t[k]) for k in fields]] for t in tracks],
            "MPPT table mismatch")
    require(table(1)==[[f"Deye №{t['slot']}",", ".join(map(str,t["inputs"])),
                         *[str(t[k]) for k in ("complete","incomplete","screened","over_threshold")]] for t in sums],
            "PV sum table mismatch")
    for t in tracks:
        record("MPPT_DAILY",dict(day=day,**t))
    record("PV_SUM_DAILY",dict(day=day,sums=sums,physical_verified=False))
