#!/usr/bin/env python3
"""V76 paired route profile; real Chromium, deterministic localhost fixtures.
No production credentials, browser session, API or external network access.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median
import threading
from time import perf_counter
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import sync_playwright
import test_rakurs_v7_app_e2e as fixture

TARGETS = {
    "overview": ".rv7-echarts[data-engine=echarts]",
    "parallel": ".pair-comparison .product-timeseries",
    "pv": ".solar-tabs .solar-tab",
    "battery": ".battery-history .battery-plots .product-timeseries",
    "grid": ".product-metric-catalog .metric",
    "load": ".product-metric-catalog .metric",
    "inverter": ".product-metric-catalog .metric",
    "trends": ".trend-card .product-timeseries",
    "history": ".history-workspace .product-timeseries",
    "archive": ".history-workspace .product-timeseries",
    "events": ".events-list",
    "modbus": ".modbus-table tbody tr",
    "registers": ".register-row",
    "settings": ".settings-panel",
    "system": ".product-health, #content .kv",
}


def metrics(cdp):
    return {v["name"]:v["value"] for v in cdp.send("Performance.getMetrics")["metrics"]}


def profile(browser, server, root, release, width, height, theme, trial, journal):
    fixture.STATIC = root / "deploy/rakurs/standalone/static"
    fixture.TEMPLATES = root / "deploy/rakurs/standalone/templates"
    fixture.TEMPLATE = Environment(loader=FileSystemLoader(str(fixture.TEMPLATES)),autoescape=True).get_template("index.html")
    origin = f"http://127.0.0.1:{server.server_port}"
    ctx = browser.new_context(viewport={"width":width,"height":height},locale="uk-UA",
                              timezone_id="Europe/Kyiv",reduced_motion="reduce",service_workers="block")
    ctx.add_init_script("localStorage.setItem('rakurs_theme',"+json.dumps(theme)+")")
    ctx.route("**/*",lambda route:route.continue_() if urlsplit(route.request.url).netloc==urlsplit(origin).netloc else route.abort())
    page = ctx.new_page()
    cdp = ctx.new_cdp_session(page)
    cdp.send("Performance.enable")
    errors, bad, calls, pending = [], [], [], set()
    page.on("pageerror",lambda exc:errors.append(str(exc)))
    def requested(req):
        p=urlsplit(req.url)
        if p.path.startswith("/api/v1/"):
            calls.append((req.method,p.path,p.query))
            pending.add(req)
    def finished(req):
        pending.discard(req)
    def response(res):
        if urlsplit(res.url).path.startswith("/api/v1/") and res.status>=400:
            bad.append((urlsplit(res.url).path,res.status))
    page.on("request",requested)
    page.on("requestfinished",finished)
    page.on("requestfailed",finished)
    page.on("response",response)

    def settle():
        # Bounded quiescence, not a networkidle promise; polling is allowed.
        deadline=perf_counter()+4
        previous=-1
        quiet_since=perf_counter()
        while perf_counter()<deadline:
            if pending or len(calls)!=previous:
                quiet_since=perf_counter()
                previous=len(calls)
            if not pending and perf_counter()-quiet_since>=.25:
                return True
            page.wait_for_timeout(50)
        return False

    def measure(route,mode):
        calls.clear()
        before_errors=len(errors)
        before_bad=len(bad)
        if mode=="warm":
            page.evaluate("performance.clearResourceTimings()")
        before=metrics(cdp)
        started=perf_counter()
        if mode=="cold":
            page.goto(origin+"/#/"+route,wait_until="load")
        else:
            page.evaluate("(r)=>location.hash='#/'+r",route)
        page.wait_for_function("(r)=>document.body.dataset.route===r",arg=route,timeout=20000).dispose()
        page.wait_for_function("""s=>[...document.querySelectorAll(s)].some(el=>el.closest('#content'))""",arg=TARGETS[route],timeout=20000).dispose()
        if route in {"parallel","grid","load","inverter","system"}:
            # Use first useful overview, not a hidden technical pane.
            selectors={"parallel":".parallel-devices .parallel-device","grid":".grid-pane-overview .product-metric-summary, .product-metric-catalog .metric",
                       "load":".load-pane-overview .product-metric-summary, .product-metric-catalog .metric",
                       "inverter":".inverter-pane-overview .product-metric-summary, .product-metric-catalog .metric",
                       "system":".product-health, .kv"}
            page.wait_for_function("""s=>[...document.querySelectorAll(s)].some(el=>el.closest('#content')&&el.checkVisibility()&&el.getBoundingClientRect().width>0)""",arg=selectors[route],timeout=20000).dispose()
        if route=="overview":
            fixture.wait_rendered(page)
        ready=(perf_counter()-started)*1000
        ready_calls=len(calls)
        ready_metrics=metrics(cdp)
        quiet=settle()
        resources=page.evaluate("""()=>performance.getEntriesByType('resource').reduce((a,e)=>{const p=new URL(e.name).pathname;if(p.startsWith('/static/')){a.count++;a.encoded+=e.encodedBodySize||0;a.transfer+=e.transferSize||0;}return a;},{count:0,encoded:0,transfer:0})""")
        assert not errors[before_errors:],(route,mode,errors[before_errors:])
        assert not bad[before_bad:],(route,mode,bad[before_bad:])
        assert all(method=="GET" for method,_,_ in calls),(route,mode,"unexpected write")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+2"),(route,width,"overflow")
        cdp.send("HeapProfiler.collectGarbage")
        final=metrics(cdp)
        counts=Counter(calls)
        result={"release":release,"width":width,"theme":theme,"trial":trial,
                "route":route,"mode":mode,"ready_ms":round(ready,3),
                "api_gets_to_ready":ready_calls,"api_gets_to_settle":len(calls),
                "duplicate_exact_gets":sum(n-1 for n in counts.values()),
                "api_by_path":dict(Counter(path for _,path,_ in calls)),
                "quiet":quiet,"pending_at_end":len(pending),
                "static_count":resources["count"],"static_encoded_bytes":resources["encoded"],
                "static_transfer_bytes":resources["transfer"],
                "main_thread_task_ms_to_ready":round(max(0,ready_metrics.get("TaskDuration",0)-before.get("TaskDuration",0))*1000,3),
                "heap_after_gc":final["JSHeapUsedSize"],"dom_nodes_after_gc":final["Nodes"],
                "listeners_after_gc":final["JSEventListeners"]}
        with journal.open("a",encoding="utf-8") as stream:
            stream.write(json.dumps(result)+"\n")
        print("RAKURS_FRONTEND_TRIAL="+json.dumps(result),flush=True)
        return result

    try:
        out=[]
        # Direct document navigation, with fixture no-store and SW blocked.
        # This is a cold document, not a cold Chromium process or network.
        for route in TARGETS:
            page.goto("about:blank",wait_until="load")
            settle()
            out.append(measure(route,"cold"))
        # Warm SPA route sequence from an already initialized overview.
        page.goto(origin+"/#/system",wait_until="load")
        page.wait_for_selector("#content .product-health:visible, #content .kv:visible",timeout=20000)
        settle()
        for route in TARGETS:
            out.append(measure(route,"warm"))
        return out
    finally:
        ctx.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("baseline",type=Path)
    p.add_argument("candidate",type=Path)
    p.add_argument("output",type=Path)
    p.add_argument("--pairs",type=int,default=2,choices=(1,2,3,4))
    p.add_argument("--releases",nargs=2,default=["75","76"],help="Labels for baseline and candidate")
    args=p.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    server=fixture.TestServer()
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    results=[]
    journal=args.output/f"v{args.releases[1]}-route-trials.jsonl"
    journal.write_text("",encoding="utf-8")
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
            try:
                for width,height,theme in ((390,844,"light"),(1440,900,"dark")):
                    for trial in range(args.pairs):
                        versions=[(args.releases[0],args.baseline),(args.releases[1],args.candidate)]
                        if trial%2:versions.reverse()
                        for release,root in versions:
                            results.extend(profile(browser,server,root.resolve(),release,width,height,theme,trial,journal))
                            with server.lock:server.calls.clear()
            finally:browser.close()
    finally:
        server.shutdown();server.server_close();thread.join(timeout=5)
    groups={}
    fields=("ready_ms","api_gets_to_ready","api_gets_to_settle","duplicate_exact_gets",
            "static_count","static_encoded_bytes","static_transfer_bytes","main_thread_task_ms_to_ready",
            "heap_after_gc","dom_nodes_after_gc","listeners_after_gc")
    for row in results:
        groups.setdefault((row["width"],row["route"],row["mode"],row["release"]),[]).append(row)
    summaries=[{"width":width,"route":route,"mode":mode,"release":release,
                "quiet_trials":sum(r["quiet"] for r in rows),"trials":len(rows),
                **{k:round(median(r[k] for r in rows),3) for k in fields}}
               for (width,route,mode,release),rows in groups.items()]
    expected=2*2*len(TARGETS)*2*args.pairs
    assert len(results)==expected and all(len(rows)==args.pairs for rows in groups.values())
    payload={"scope":"local no-store API fixtures; SW blocked; cold document and warm hash navigation; timings exclude production network/database; readiness is route-specific first useful content, not full completion",
             "trials":results,"medians":summaries}
    (args.output/f"v{args.releases[1]}-route-profile.json").write_text(json.dumps(payload,indent=2),encoding="utf-8")
    for row in summaries:
        print(f"RAKURS_V{args.releases[1]}_FRONTEND_MEDIAN="+json.dumps(row),flush=True)
    print(f"RAKURS_V{args.releases[1]}_FRONTEND_PROFILE=PASS ROUTES={len(TARGETS)} TRIALS={len(results)}",flush=True)


if __name__=="__main__":
    main()
