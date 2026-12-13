"""Live read-only acceptance of voltage timeline partitions and displayed evidence."""
from datetime import datetime
from decimal import Decimal as D
from urllib.parse import urlsplit, parse_qs
from manual_rakurs_v173_derived import BASE, check, emit, main

STATES=("normal_window","all_low","partial_low","outside_window","transition","unknown")
DAY="2026-12-12"


def seconds(a,b):
    dt=datetime.fromisoformat(b)-datetime.fromisoformat(a)
    return D(dt.days*86400+dt.seconds)+D(dt.microseconds)/1000000


def accept(page,_responses):
    page.goto(BASE+"/#/grid")
    grid=page.locator(".grid-day")
    date=grid.locator(".grid-day-head input[type=date]")
    date.wait_for()
    def match(r):
        u=urlsplit(r.url);q=parse_qs(u.query)
        return u.path=="/api/v1/grid/day" and q.get("day")==[DAY] and q.get("slot")==["1"] and q.get("method")==["verified-v1"]
    with page.expect_response(match,timeout=90000) as capture:
        date.evaluate("(e,v)=>{e.value=v;e.dispatchEvent(new Event('change',{bubbles:true}))}",DAY)
    response=capture.value
    check(response.status==200,"grid HTTP")
    data=response.json()
    check(data["scope"]=="grid_wide_frame_v1" and data["slot_no"]==1 and data["state"]=="available","grid source")
    r=data["timeline"]
    check(r["method"]=="grid_endpoint_timeline_v1" and not r["physical_verified"] and not r["continuous_outage_verified"] and r["max_gap_seconds"]==45,"timeline contract")
    check(r["start"]==data["start"] and r["end"]==data["cutoff"] and D(r["expected_seconds"])==86400,"day bounds")
    totals={k:D(r["state_seconds"][k]) for k in STATES}
    check(sum(totals.values())==D(r["expected_seconds"]) and all(v>=0 for v in totals.values()),"day partition")
    box=grid.locator(".grid-timeline[data-grid-timeline=available]")
    box.wait_for()
    box.locator("summary").click()
    check(D(box.get_attribute("data-expected-seconds"))==86400,"displayed duration")
    sums=dict.fromkeys(STATES,D(0))
    rows=box.locator("[data-grid-hour-start]")
    check(rows.count()==len(r["hours"])==24,"hour inventory")
    prev=r["start"]
    for i,h in enumerate(r["hours"]):
        check(h["start"]==prev and D(h["expected_seconds"])==seconds(h["start"],h["end"])==3600,"hour boundary")
        prev=h["end"]
        row=rows.nth(i)
        check(row.get_attribute("data-grid-hour-start")==h["start"] and row.get_attribute("data-grid-hour-end")==h["end"],"hour DOM bounds")
        values={k:D(h["state_seconds"][k]) for k in STATES}
        check(sum(values.values())==3600 and all(v>=0 for v in values.values()),"hour partition")
        for k,v in values.items():
            check(D(row.locator(f"[data-timeline-state={k}]").get_attribute("data-seconds"))==v,"hour DOM "+k)
            sums[k]+=v
    check(prev==r["end"] and sums==totals,"hour/day parity")
    for k,v in totals.items():
        check(D(box.locator(f".weather-stats [data-timeline-state={k}]").get_attribute("data-seconds"))==v,"total DOM "+k)
    events=r["events"]
    check(len(events)==min(200,r["event_count"]) and r["events_truncated"]==(r["event_count"]>200),"event bound")
    event_rows=box.locator("[data-event-kind]")
    check(event_rows.count()==len(events),"event DOM count")
    for i,e in enumerate(events):
        check(0<seconds(e["start"],e["end"])<=45 and e["first_frame_id"]!=e["last_frame_id"],"event bracket")
        check((e["from_state"],e["to_state"])==(("normal_window","all_low") if e["kind"]=="voltage_loss_candidate" else ("all_low","normal_window")),"event states")
        row=event_rows.nth(i)
        check(row.get_attribute("data-event-kind")==e["kind"] and row.get_attribute("data-event-start")==e["start"] and row.get_attribute("data-event-end")==e["end"],"event DOM")
    emit("GRID_TIMELINE_PASS",day=DAY,slot=1,hours=len(r["hours"]),seconds=totals,events=r["event_count"],shown=len(events),physical_outage_verified=False)


if __name__=="__main__":
    main(accept)
    print("RAKURS_V166_GRID_TIMELINE=PASS G7=OPEN")
