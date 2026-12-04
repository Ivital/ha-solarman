#!/usr/bin/env python3
"""Chromium lifecycle soak with local read-only API fixtures (never production).

Default: short CI regression. Optional --seconds 7200: real wall-clock soak.
Heap and DOM counters are sampled at the same quiescent route after GC.
These are renderer measurements, not OS RSS or proof of absence of all leaks.
"""
import argparse
import json
import statistics
import threading
import time
from pathlib import Path

import test_rakurs_v7_app_e2e as fixture


def run(seconds,minimum_cycles,interval):
    from jinja2 import Environment,FileSystemLoader
    from playwright.sync_api import sync_playwright
    env=Environment(loader=FileSystemLoader(str(fixture.TEMPLATES)),autoescape=True)
    fixture.TEMPLATE=env.get_template("index.html")
    fixture.PAGE_TEMPLATES.update({name:env.get_template(name+".html") for name in ("login","deye_server")})
    server=fixture.TestServer()
    threading.Thread(target=server.serve_forever,daemon=True).start()
    base="http://127.0.0.1:"+str(server.server_port)
    samples=[]
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
            try:
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="no-preference")
                page=context.new_page()
                errors=[]
                page.on("pageerror",lambda error:errors.append(str(error)))
                cdp=context.new_cdp_session(page)
                cdp.send("Performance.enable")
                page.goto(base+"/",wait_until="load")
                # Do not let the measuring harness retain DOM element handles.
                # CDP evaluates primitives by value, with no Playwright locator,
                # utility-world polling task, or remote object reference.
                def evaluate(expression):
                    result=cdp.send("Runtime.evaluate",{"expression":expression,"returnByValue":True})
                    if result.get("exceptionDetails"):raise AssertionError(result["exceptionDetails"])
                    return result["result"].get("value")
                def wait(expression,timeout=20):
                    deadline=time.monotonic()+timeout
                    while time.monotonic()<deadline:
                        if evaluate(expression):return
                        time.sleep(.05)
                    raise AssertionError("Timeout: "+expression)
                def overview_ready():
                    wait("!!document.querySelector('.rv7 [data-node=pv1]') && !!document.querySelector('.rv7-echarts[data-engine=echarts]')")
                overview_ready()
                def visit(route,selector):
                    evaluate("location.hash="+json.dumps("#/"+route)+";true")
                    wait("document.body.dataset.route==="+json.dumps(route)+" && !!document.querySelector("+json.dumps("#content "+selector)+")")
                def quiet():
                    wait("""RakursProductCharts.diagnostics().instances===0 &&
                      RakursProductCharts.diagnostics().pending===0 && RakursV7.diagnostics().scopes===0 &&
                      RakursV7.diagnostics().flowFrames===0 && RakursV7.diagnostics().observedCharts===0""")
                def measure(index):
                    quiet()
                    # Let queued observer callbacks and cancelled fetches settle.
                    time.sleep(.25)
                    cdp.send("HeapProfiler.collectGarbage")
                    time.sleep(.10)
                    cdp.send("HeapProfiler.collectGarbage")
                    heap=cdp.send("Runtime.getHeapUsage")
                    dom=cdp.send("Memory.getDOMCounters")
                    row={"cycle":index,"elapsed_seconds":round(time.monotonic()-started,2),
                         "heap_bytes":int(heap["usedSize"]),"documents":dom["documents"],
                         "nodes":dom["nodes"],"listeners":dom["jsEventListeners"],
                         "attached_nodes":evaluate("document.querySelectorAll('*').length")}
                    samples.append(row)
                    print("V69_BROWSER_SAMPLE "+json.dumps(row),flush=True)
                def workspace_roundtrip(route,selector):
                    visit(route,selector)
                    count=evaluate("document.querySelectorAll('#content .solar-tabs button[aria-controls]').length")
                    assert count>=2,(route,count)
                    # Select each pane and allow chart observers to process the transition.
                    for pane in range(count):
                        evaluate("document.querySelectorAll('#content .solar-tabs button[aria-controls]')["+str(pane)+"].click();true")
                        wait("document.querySelectorAll('#content .solar-workspace>.solar-pane:not([hidden])').length===1")
                        time.sleep(.08)
                    evaluate("document.querySelector('#content .solar-tabs button[aria-controls]').click();true")
                workspaces=[("pv",".solar-tabs"),("battery",".battery-tabs"),("grid",".grid-tabs"),
                            ("load",".load-tabs"),("inverter",".inverter-tabs"),("parallel",".parallel-tabs"),
                            ("trends",".trends-tabs"),("system",".system-tabs")]
                started=time.monotonic()
                index=0
                while index<minimum_cycles or time.monotonic()-started<seconds:
                    visit("overview",".rv7 [data-node='pv1']")
                    overview_ready()
                    if interval:time.sleep(interval)
                    visit("trends",".trend-card .product-echarts[data-engine=echarts]")
                    if interval:time.sleep(interval)
                    workspace_roundtrip(*workspaces[index%len(workspaces)])
                    visit("system",".product-health")
                    quiet()
                    assert not errors,errors[:5]
                    assert evaluate("document.querySelectorAll('.product-echarts-canvas').length")==0
                    with server.lock:
                        assert all(verb=="GET" for verb,_ in server.calls)
                        server.calls.clear()
                    index+=1
                    measure(index)
                    # Persist progress in case a long test is interrupted.
                    (fixture.OUT/"v69-soak-samples.json").write_text(json.dumps(samples,indent=2),encoding="utf-8")
                warm=samples[2:5];tail=samples[-3:]
                assert len(warm)==len(tail)==3
                limits={"heap_bytes":16*1024*1024,"nodes":500,"listeners":250,"documents":5}
                summary={}
                for key,slack in limits.items():
                    before=statistics.median(row[key] for row in warm)
                    after=statistics.median(row[key] for row in tail)
                    budget=max(slack,before*.35)
                    summary[key]={"baseline_median":before,"final_median":after,"allowed_growth":budget}
                    assert after-before<=budget,(key,before,after,budget)
                report={"result":"PASS","cycles":index,"elapsed_seconds":round(time.monotonic()-started,2),
                        "scope":"local Chromium fixtures; post-GC renderer counters; rotating all eight tabbed workspaces", "summary":summary}
                (fixture.OUT/"v69-soak-report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
                print("RAKURS_V69_BROWSER_SOAK=PASS "+json.dumps(report),flush=True)
                cdp.detach()
                context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds",type=int,default=0)
    parser.add_argument("--cycles",type=int,default=12)
    parser.add_argument("--interval",type=int,default=0,help="seconds on each chart route")
    args=parser.parse_args()
    if not 0<=args.seconds<=86400 or not 8<=args.cycles<=10000 or not 0<=args.interval<=120:
        parser.error("invalid soak duration/cycles/interval")
    run(args.seconds,args.cycles,args.interval)
