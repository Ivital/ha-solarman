#!/usr/bin/env python3
"""Continuous real Chromium lifecycle check, against local API fixtures only."""
import argparse
import collections
import json
import statistics
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import sync_playwright
import test_rakurs_v7_app_e2e as fixture


def wait_node(page, selector):
    page.wait_for_function("(selector)=>!!document.querySelector(selector)",
                           arg=selector, timeout=20000).dispose()


def run(args):
    fixture.TEMPLATE=Environment(loader=FileSystemLoader(str(fixture.TEMPLATES)),autoescape=True).get_template("index.html")
    server=fixture.TestServer()
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    base=f"http://127.0.0.1:{server.server_port}"
    out=Path(args.output)
    out.mkdir(parents=True,exist_ok=True)
    samples=[]
    begun=time.monotonic()
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
            try:
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="no-preference")
                page=context.new_page()
                errors=[]
                pending=set()
                calls=collections.Counter()
                def requested(req):
                    if urlsplit(req.url).path.startswith("/api/v1/"):
                        pending.add(req)
                        calls[urlsplit(req.url).path]+=1
                def finished(req):
                    pending.discard(req)
                page.on("request",requested)
                page.on("requestfinished",finished)
                page.on("requestfailed",finished)
                page.on("pageerror",lambda exc:errors.append(str(exc)))
                cdp=context.new_cdp_session(page)
                cdp.send("Performance.enable")
                page.goto(base+"/#/system",wait_until="load")
                wait_node(page,".product-health")
                page.evaluate("window.__soakHosts=[];window.__soakOverview=[]")
                while len(samples)<args.cycles or time.monotonic()-begun<args.seconds:
                    n=len(samples)
                    route=("overview","trends","battery")[n%3]
                    page.evaluate("(route)=>location.hash='#/'+route",route)
                    if route=="overview":
                        fixture.wait_rendered(page)
                        wait_node(page,".rv7-monitor-comet-head")
                        wait_node(page,'input[aria-label="Час архівного запису"]')
                        page.evaluate("""()=>{for(const selector of [".v7-host",".rv7",".rv7-echarts"]){const node=document.querySelector(selector);if(node)window.__soakOverview.push({selector,ref:new WeakRef(node)});}}""")
                        page.evaluate("""()=>{const s=document.querySelector('input[aria-label="Час архівного запису"]');if(s){s.value=s.min;s.dispatchEvent(new Event('input',{bubbles:true}));}}""")
                    elif route=="trends":
                        wait_node(page,".trend-card .product-echarts[data-engine=echarts]")
                        page.wait_for_function("document.querySelectorAll('.trend-card .product-echarts[data-engine=echarts]').length>=4").dispose()
                        # Exercise the real ZRender mousemove path before disposal.
                        rect=page.evaluate("""()=>{const el=document.querySelector(".trend-card .product-echarts-canvas");if(!el)return null;el.scrollIntoView({block:"center"});const r=el.getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height};}""")
                        if rect:
                            page.mouse.move(rect["x"]+rect["width"]*.5,rect["y"]+rect["height"]*.5)
                        page.evaluate("()=>{const h=document.querySelector('.trend-card .product-echarts');if(h)window.__soakHosts.push(new WeakRef(h));}")
                    else:
                        wait_node(page,".product-metric-catalog .metric")
                        wait_node(page,".battery-history")
                    if args.dwell:
                        page.wait_for_timeout(args.dwell*1000)
                    page.evaluate("location.hash='#/system'")
                    wait_node(page,".product-health")
                    page.wait_for_function("""()=>{const c=RakursProductCharts.diagnostics(),v=RakursV7.diagnostics();return c.instances===0&&c.pending===0&&!c.hoverPending&&!c.hoverFrame&&v.scopes===0&&v.flowFrames===0&&v.observedCharts===0;}""",timeout=20000).dispose()
                    deadline=time.monotonic()+20
                    while pending and time.monotonic()<deadline:
                        page.wait_for_timeout(100)
                    assert not pending, f"Outstanding API requests: {len(pending)}"
                    page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
                    cdp.send("HeapProfiler.collectGarbage")
                    # Allow queued native observer/animation callbacks and weak references to settle.
                    page.wait_for_timeout(100)
                    cdp.send("HeapProfiler.collectGarbage")
                    m={v["name"]:v["value"] for v in cdp.send("Performance.getMetrics")["metrics"]}
                    retained=page.evaluate("()=>{window.__soakHosts=window.__soakHosts.filter(r=>r.deref()!==undefined);return window.__soakHosts.length;}")
                    overview_retained=page.evaluate("""()=>{window.__soakOverview=window.__soakOverview.filter(x=>x.ref.deref()!==undefined);return Object.fromEntries([".v7-host",".rv7",".rv7-echarts"].map(k=>[k,window.__soakOverview.filter(x=>x.selector===k).length]));}""")
                    live_nodes=page.evaluate("document.getElementsByTagName('*').length")
                    sample={"retained_overview":overview_retained,"connected_elements":live_nodes,"cycle":n+1,"route":route,"elapsed_seconds":round(time.monotonic()-begun,2),
                            "heap_bytes":m["JSHeapUsedSize"],"nodes":m["Nodes"],"listeners":m["JSEventListeners"],
                            "documents":m["Documents"],"retained_chart_hosts":retained,"pending_api":len(pending),
                            "charts":page.evaluate("RakursProductCharts.diagnostics()"),"overview":page.evaluate("RakursV7.diagnostics()")}
                    samples.append(sample)
                    with (out/"lifecycle-soak.jsonl").open("a",encoding="utf-8") as log:
                        log.write(json.dumps(sample)+"\n")
                    print("RAKURS_LIFECYCLE_SAMPLE="+json.dumps(sample),flush=True)
                    # Do not accumulate the fixture's request history indefinitely.
                    with server.lock:
                        server.calls.clear()
                    assert not errors,errors
                first=statistics.median(s["heap_bytes"] for s in samples[:min(6,len(samples))])
                last=statistics.median(s["heap_bytes"] for s in samples[-6:])
                report={"scope":"local API fixture; Chromium; not a production load test",
                        "cycles":len(samples),"elapsed_seconds":time.monotonic()-begun,
                        "first_heap_median":first,"last_heap_median":last,
                        "peak_nodes":max(s["nodes"] for s in samples),
                        "peak_retained_hosts":max(s["retained_chart_hosts"] for s in samples),
                        "api_calls":dict(calls),"samples":samples}
                # Compare the same route after warmup, not first-load allocation.
                overview=[s for s in samples if s["route"]=="overview"]
                early=overview[1:4] if len(overview)>=5 else overview[:1]
                late=overview[-3:] if len(overview)>=5 else overview[-1:]
                growth={k:statistics.median(s[k] for s in late)-statistics.median(s[k] for s in early) for k in ("nodes","listeners","heap_bytes")}
                report["overview_growth_after_warmup"]=growth
                report["gate"]={"max_node_growth":500,"max_listener_growth":32,"max_heap_growth_bytes":2000000}
                failures=[]
                if samples[-1]["retained_chart_hosts"]:failures.append("retained chart hosts")
                if any(samples[-1]["retained_overview"].values()):failures.append("retained overview hosts")
                if growth["nodes"]>500:failures.append("DOM growth")
                if growth["listeners"]>32:failures.append("listener growth")
                if growth["heap_bytes"]>2000000:failures.append("heap growth")
                report["failures"]=failures
                (out/"lifecycle-soak.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
                assert not failures, f"Lifecycle regression: {failures}; growth={growth}; last={samples[-1]}"
                print("RAKURS_LIFECYCLE_SOAK=PASS CYCLES="+str(len(samples))+" ELAPSED_SECONDS="+str(round(report["elapsed_seconds"],2)),flush=True)
                context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycles",type=int,default=30)
    parser.add_argument("--seconds",type=int,default=0)
    parser.add_argument("--dwell",type=float,default=0)
    parser.add_argument("--output",default="artifacts/lifecycle")
    args=parser.parse_args()
    if not 6<=args.cycles<=10000 or not 0<=args.seconds<=10800 or not 0<=args.dwell<=120:
        parser.error("Invalid bounded soak configuration")
    run(args)
