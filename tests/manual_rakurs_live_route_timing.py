"""Read-only browser timing audit; execute from the deployed main checkout.

Measures observed DOM transitions (sampled, not a paint profiler), request
completion, and route quiescence. No settings changes or production writes.
"""
import collections
import json
import re
import time
from urllib.parse import urlsplit, parse_qs
from manual_rakurs_v173_derived import main, emit, DOM

ROUTES = {
    "overview": [".rv7-diagram-card[data-frame-state=ready]", ".rv7-monitor-kpis",
                 ".rv7-frame-balance", ".rv7-echarts", ".overview-weather-days",
                 ".rakurs-energy-body", ".overview-site-balance"],
    "pv": [".solar-tabs", ".solar-analysis", ".product-mppt",
           ".product-timeseries", ".product-metric-summary", ".product-metric-catalog"],
    "battery": [".battery-history", ".battery-latest", ".battery-plots .product-timeseries",
                ".battery-frame", ".product-metric-summary", ".product-metric-catalog"],
    "grid": [".grid-day", ".product-metric-summary", ".product-metric-catalog", ".product-timeseries"],
    "load": [".load-profile", ".product-metric-summary", ".product-metric-catalog", ".product-timeseries"],
    "inverter": [".product-metric-catalog", ".product-metric-summary", ".product-timeseries"],
    "parallel": [".pair-comparison", ".pair-live-balance", ".pair-comparison .product-timeseries"],
    "trends": [".trend-card", ".trend-card .product-timeseries"],
    "history": [".history-workspace", ".history-workspace .product-timeseries"],
    "archive": [".history-workspace", ".history-workspace .product-timeseries"],
    "events": [".events-list"], "modbus": [".modbus-table tbody tr"],
    "registers": [".register-row"], "system": [".kv"],
    "settings": [".settings-panel"], "jsonl-review": [".settings-panel", ".jsonl-history"]
}
CURSOR = "2026-12-16T10:30:59.526284Z"
SAMPLE = r"""selectors => {
 const root=document.querySelector('#content');
 const visible=e=>!!e&&e.getClientRects().length>0&&getComputedStyle(e).visibility==='visible';
 const groups={};
 for(const selector of selectors){
   const els=[...root.querySelectorAll(selector)], shown=els.filter(visible);
   // Counts of numeric-looking fields are observations only, not validation.
   const text=shown.map(e=>(e.textContent||'').slice(0,20000)).join(' ');
   groups[selector]=[els.length,shown.length,(text.match(/[-+−]?\d+(?:[.,]\d+)?\s*(?:кВт|кВт·год|%|В|А|Гц|°C)/g)||[]).length];
 }
 const pending=[...root.querySelectorAll('.rv7-chart-status,[aria-busy=true],[data-state=loading],p.subtle,[role=status]')]
   .filter(visible).filter(e=>e.getAttribute('aria-busy')==='true'||e.dataset.state==='loading'||
       /^(Завантаження|Читання|Отримання|Зачекайте)/i.test((e.textContent||'').trim()))
   .map(e=>(e.textContent||'').trim().slice(0,100)).slice(0,16);
 const board=root.querySelector('.rv7-diagram-card');
 const kpis=[...root.querySelectorAll('.rv7-monitor-kpi strong')];
 const balance=root.querySelector('.rv7-frame-balance');
 const parts=['.rv7-monitor-kpis','.rv7-schema-wrap','.rv7-frame-balance','.rv7-history-time','.rv7-status-date'];
 return {route:document.body.dataset.route,groups,pending,
   frame:board?.dataset.frameState||null,
   frameVisible:parts.map(q=>visible(root.querySelector(q))),
   kpiVisible:kpis.filter(visible).length,
   kpiValues:kpis.map(e=>e.textContent),
   balance:balance?.dataset.state||null,
   batch:balance?.dataset.batchId||null,
   cursor:window.RakursProductCharts?.getCursor?.()||null,
   meta:root.querySelector('.rv7-card-meta')?.textContent||null,
   timeOrigin:performance.timeOrigin};
}"""

def accept(page, responses):
    page.locator(".v7-host").wait_for(timeout=60000)
    origin=page.evaluate("() => performance.timeOrigin")
    # Avoid duplicate transition to the initial route and include first real
    # navigation, not the login redirect.
    current=None
    tracked={}
    def req_key(req):
        u=urlsplit(req.url)
        if not u.path.startswith("/api/v1/"):
            return None
        q=parse_qs(u.query)
        flags={k:q[k][0] for k in ("group","method","mode","period","net","paired","resolution","cached") if k in q}
        if "keys" in q:
            flags["key_count"]=len(q["keys"][0].split(","))
        return u.path+(" "+json.dumps(flags,sort_keys=True) if flags else "")
    def started(req):
        if current is None:return
        key=req_key(req)
        if key is None:return
        row={"endpoint":key,"start_ms":round((time.monotonic()-current["start"])*1000)}
        current["requests"].append(row)
        tracked[req]=(current,row)
    def responded(res):
        item=tracked.get(res.request)
        if item:
            owner,row=item
            row["status"]=res.status
            row["headers_ms"]=round((time.monotonic()-owner["start"])*1000)
    def completed(req,failed=False):
        item=tracked.pop(req,None)
        if not item:return
        owner,row=item
        row["end_ms"]=round((time.monotonic()-owner["start"])*1000)
        row["duration_ms"]=row["end_ms"]-row["start_ms"]
        if failed:row["failed"]=str(req.failure or "failed")[:100]
    page.on("request",started)
    page.on("response",responded)
    page.on("requestfinished",completed)
    page.on("requestfailed",lambda req:completed(req,True))

    def measure(name,route,action,expected_cursor=None):
        nonlocal current
        current={"start":time.monotonic(),"requests":[]}
        owner=current
        action()
        timeline=[];last_sig=None;last_change=0;ready_at=None;first_data=None
        first_group={};last_group={};partial_pending=[];snapshot=None
        settled=False
        while True:
            snapshot=page.evaluate(SAMPLE,ROUTES[route])
            elapsed=round((time.monotonic()-owner["start"])*1000)
            assert snapshot["timeOrigin"]==origin,"Unexpected document reload"
            correct=snapshot["route"]==route
            # The primary selector is an observation milestone; other blocks
            # and requests determine quiescence. Empty data can be legitimate.
            primary=correct and snapshot["groups"][ROUTES[route][0]][1]>0
            if expected_cursor:
                primary=primary and snapshot["cursor"]==expected_cursor and snapshot["frame"]=="ready" and snapshot["balance"]=="available"
            if correct:
                for key,group in snapshot["groups"].items():
                    if group[1]>0:
                        first_group.setdefault(key,elapsed)
                    if not timeline or group!=previous_groups.get(key):
                        last_group[key]=elapsed
                if first_data is None and any(g[2]>0 for g in snapshot["groups"].values()):
                    first_data=elapsed
                if ready_at is None and primary:ready_at=elapsed
                if snapshot["frame"]=="loading" and (snapshot["kpiVisible"] or any(snapshot["frameVisible"])):
                    partial_pending.append(elapsed)
                sig=json.dumps({k:snapshot[k] for k in ("groups","pending","frame","frameVisible","kpiVisible","kpiValues","balance","batch","cursor","meta")},sort_keys=True)
                if sig!=last_sig:
                    last_sig=sig;last_change=elapsed
                    previous_groups=snapshot["groups"]
                    timeline.append({"ms":elapsed,"groups":snapshot["groups"],"pending":snapshot["pending"],
                                     "frame":snapshot["frame"],"frame_visible":snapshot["frameVisible"],
                                     "kpi_visible":snapshot["kpiVisible"],"balance":snapshot["balance"],
                                     "cursor":snapshot["cursor"],"meta":snapshot["meta"]})
            active=sum("end_ms" not in r for r in owner["requests"])
            network_last=max((r.get("end_ms",r["start_ms"]) for r in owner["requests"]),default=0)
            if primary and not active and not snapshot["pending"] and elapsed-max(last_change,network_last)>=1500:
                settled=True;break
            if elapsed>=60000:break
            page.wait_for_timeout(120)
        rows=owner["requests"]
        current=None
        emit("ROUTE_TIMING",name=name,route=route,first_primary_ms=ready_at,
             first_numeric_ms=first_data,settled_ms=elapsed if settled else None,
             observed_until_ms=elapsed,settled=settled,first_group_ms=first_group,
             last_group_change_ms=last_group,visible_loading_samples=partial_pending,
             api_requests=len(rows),api_incomplete=sum("end_ms" not in r for r in rows),
             api_failures=sum(bool(r.get("failed")) or r.get("status",0)>=400 for r in rows),
             final=snapshot)
        emit("ROUTE_TRANSITIONS",name=name,changes=len(timeline),timeline=timeline[:80],
             truncated=len(timeline)>80)
        emit("ROUTE_NETWORK",name=name,counts=dict(collections.Counter(r["endpoint"] for r in rows)),
             requests=rows)
        return {"name":name,"route":route,"settled":settled,"ms":elapsed,
                "first":ready_at,"partial":len(partial_pending),"requests":len(rows)}

    def nav(route):
        return lambda:page.evaluate("(r)=>location.hash='#/'+r",route)

    allowed=set(page.locator(".nav a[href^='#/']").evaluate_all(
        "els=>els.map(e=>e.getAttribute('href').slice(2))"))
    selected=[r for r in ROUTES if r in allowed]
    emit("AUDIT_SCOPE",allowed=sorted(allowed),routes=selected,
         sample_interval_ms=120,quiet_window_ms=1500,deadline_ms=60000,
         note="DOM sampling, not a proof of every rendered frame; offscreen lazy sections excluded unless loaded")
    results=[]
    page.evaluate("()=>location.hash='#/events'")
    page.locator(".events-list").first.wait_for(state="attached",timeout=60000)
    for pass_no in (1,2):
        for route in selected:
            results.append(measure(f"pass{pass_no}:{route}",route,nav(route)))
    # Explicitly return to latest before testing the known historical minute.
    if page.evaluate("()=>document.body.dataset.route")!="overview":
        results.append(measure("overview:before_archive","overview",nav("overview")))
    latest=page.get_by_role("button",name="Останній запис",exact=True)
    if latest.count() and latest.first.is_visible():
        results.append(measure("overview:latest","overview",lambda:latest.first.click()))
    minute=page.locator("#archive-minute-form input")
    minute.wait_for(timeout=60000)
    minute.fill("2026-12-16T12:30")
    results.append(measure("archive:known_minute","overview",
                   lambda:page.locator("#archive-minute-form button").click(),CURSOR))
    def verify_known():
        dom=page.evaluate(DOM)
        assert dom["kpi"]=={"pv":"1,383 кВт","load":"4,794 кВт","battery":"87,0 %","grid":"0,000 кВт","generator":"0,000 кВт"},dom
        assert dom["metrics"]==["5,016 кВт","4,794 кВт","+0,222 кВт"],dom
        assert page.evaluate("()=>RakursProductCharts.getCursor()")==CURSOR
        emit("KNOWN_ARCHIVE_VALUES",kpi=dom["kpi"],metrics=dom["metrics"])
    try:
        verify_known()
        emit("KNOWN_ARCHIVE_CHECK",state="PASS")
    except Exception as exc:
        emit("KNOWN_ARCHIVE_CHECK",state="FAIL",error=str(exc)[:500])
    results.append(measure("archive:leave","events",nav("events")))
    results.append(measure("archive:return","overview",nav("overview"),CURSOR))
    try:
        verify_known()
        emit("KNOWN_ARCHIVE_RETURN_CHECK",state="PASS")
    except Exception as exc:
        emit("KNOWN_ARCHIVE_RETURN_CHECK",state="FAIL",error=str(exc)[:500])
    # Check whether a live refresh actually destroys the existing chart.
    latest=page.get_by_role("button",name="Останній запис",exact=True).first
    if latest.is_visible():
        results.append(measure("live:restore","overview",lambda:latest.click()))
        page.evaluate("()=>{window.__rakursAuditChart=document.querySelector('.rv7-chart-card');}")
        results.append(measure("live:visibility_refresh","overview",
                       lambda:page.evaluate("()=>document.dispatchEvent(new Event('visibilitychange'))")))
        emit("LIVE_CHART_IDENTITY",same_node=page.evaluate("()=>window.__rakursAuditChart===document.querySelector('.rv7-chart-card')"),
             chart_present=page.locator(".rv7-chart-card").count()>0)
        page.evaluate("()=>delete window.__rakursAuditChart")
    emit("TIMING_SUMMARY",results=results,unsettled=[r["name"] for r in results if not r["settled"]],
         visible_partial_archive=[r["name"] for r in results if r["partial"]])
    print("RAKURS_ROUTE_TIMING_AUDIT=COMPLETE",flush=True)

if __name__=="__main__":
    main(accept)
