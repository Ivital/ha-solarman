"""One read-only live session for event search, stable cursors and seven-day states."""
from datetime import datetime
from urllib.parse import parse_qs, urlsplit
from manual_rakurs_v173_derived import BASE, check, emit, main


def identity(r):
    return datetime.fromisoformat(r["observed_at_utc"]),int(r["id"])


def page_contract(data):
    check(data["method"]=="keyset-v1" and data["data_source"]=="mysql","event source")
    rows=data["events"]
    ids=[identity(r) for r in rows]
    check(ids==sorted(set(ids),reverse=True),"unique event order")
    check(all(i<=int(data["snapshot"]) for _,i in ids),"snapshot boundary")
    check(len(rows)<=data["limit"],"event page limit")
    if data["has_more"]:
        check(data["next_cursor"]=={"before_at":rows[-1]["observed_at_utc"],
                                     "before_id":rows[-1]["id"]},"next event cursor")
    else:
        check(data["next_cursor"] is None,"end event cursor")
    return ids


def request(page,params):
    data=page.evaluate("""async p=>{
      const r=await fetch('/api/v1/events?'+new URLSearchParams(p),{cache:'no-store'});
      if(!r.ok)throw Error('event HTTP '+r.status);return r.json();
    }""",params)
    page_contract(data)
    return data


def accept(page,_responses):
    page.goto(BASE+"/#/events")
    bar=page.locator(".event-filter")
    search=bar.get_by_label("Пошук подій")
    search.wait_for()
    page.locator(".state-lanes[data-history-status=ready]").wait_for(timeout=120000)
    params={"method":"keyset-v1","limit":"2","end":datetime.now().astimezone().isoformat()}
    first=request(page,params)
    fixed={**params,"snapshot":first["snapshot"]}
    next_count=0
    if first["has_more"]:
        second=request(page,{**fixed,**first["next_cursor"]})
        check(second["snapshot"]==first["snapshot"],"stable snapshot")
        check(all(i<identity(first["events"][-1]) for i in page_contract(second)),"strict next page")
        next_count=len(second["events"])
    check(page_contract(request(page,fixed))==page_contract(first),"stable first page")
    term=first["events"][0].get("event_code") if first["events"] else None
    term=term if isinstance(term,str) and 0<len(term)<=120 else "%_!"
    search.fill(term)
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/events" and
                              parse_qs(urlsplit(r.url).query).get("q")==[term]) as captured:
        bar.get_by_role("button",name="Знайти").click()
    response=captured.value
    check(response.status==200,"search HTTP")
    filtered=response.json()
    page_contract(filtered)
    page.wait_for_function("""ids=>JSON.stringify([...document.querySelectorAll('.events-list [data-event-id]')].map(e=>e.dataset.eventId))===JSON.stringify(ids)""",arg=[r["id"] for r in filtered["events"]])
    if first["events"] and term==first["events"][0].get("event_code"):
        check(bool(filtered["events"]),"existing event search")
    if not filtered["events"]:
        bar.locator("..").get_by_text("Подій обладнання поки немає",exact=True).wait_for()
    emit("EVENT_CURSOR_PASS",first_rows=len(first["events"]),next_rows=next_count,
         actual_next_page_exercised=first["has_more"],search_rows=len(filtered["events"]),
         positive_search_exercised=bool(filtered["events"]))

    requests=[]
    def observe(r):
        u=urlsplit(r.url);q=parse_qs(u.query)
        if u.path=="/api/v1/history/range" and q.get("purpose")==["state-timeline-v1"]:
            if datetime.fromisoformat(q["end"][0])-datetime.fromisoformat(q["start"][0])>__import__("datetime").timedelta(days=3):
                requests.append((r,q))
    page.on("response",observe)
    timeline=page.locator(".state-timeline")
    timeline.get_by_label("Період історії станів").select_option("168")
    page.wait_for_function("""()=>{const e=document.querySelector('.state-lanes[data-history-hours="168"]');return e&&['ready','partial'].includes(e.dataset.historyStatus)}""",timeout=240000)
    lanes=timeline.locator(".state-lanes")
    check(lanes.get_attribute("data-history-status")=="ready","seven-day history incomplete")
    counts={}
    pages=0
    for r,q in requests:
        check(r.status==200,"history HTTP")
        payload=r.json()
        check(payload["data_source"]=="mysql" and len(payload["points"])<=5000,"bounded raw page")
        key=(q["device"][0],q["key"][0])
        counts[key]=counts.get(key,0)+len(payload["points"])
        pages+=1
    check(bool(counts),"seven-day history API requests")
    rows=lanes.locator(".state-row")
    check(rows.count()>0,"history rows")
    for row in rows.all():
        key=(row.get_attribute("data-history-device"),row.get_attribute("data-history-signal"))
        check(int(row.get_attribute("data-history-samples"))==counts[key],"raw sample inventory")
    check(all(n<=100000 for n in counts.values()),"series limit")
    emit("STATE_7DAY_PASS",hours=168,series=len(counts),pages=pages,
         raw_samples=sum(counts.values()),lanes=rows.count(),retrospective=True)


if __name__=="__main__":
    main(accept)
    print("RAKURS_V166_EVENT_HISTORY=PASS G7=OPEN")
