#!/usr/bin/env python3
"""Paired real Chromium benchmark of the deployed release and candidate.
Only local deterministic API doubles; no production access or performance claims.
"""
import json
import statistics
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import sync_playwright
import test_rakurs_v7_app_e2e as fixture

BASE = Path(sys.argv[1]).resolve()
HEAD = Path(sys.argv[2]).resolve()
OUT = Path(sys.argv[3]).resolve()
BASE_LABEL, HEAD_LABEL = sys.argv[4:6] if len(sys.argv)>=6 else ("51","52")
OUT.mkdir(parents=True, exist_ok=True)


def metrics(cdp):
    return {m["name"]:m["value"] for m in cdp.send("Performance.getMetrics")["metrics"]}


def run_one(browser, server, root, width, height, theme):
    fixture.STATIC = root / "deploy/rakurs/standalone/static"
    fixture.TEMPLATES = root / "deploy/rakurs/standalone/templates"
    fixture.TEMPLATE = Environment(loader=FileSystemLoader(str(fixture.TEMPLATES)),autoescape=True).get_template("index.html")
    server.calls.clear()
    ctx = browser.new_context(viewport={"width":width,"height":height},locale="uk-UA",reduced_motion="no-preference")
    ctx.add_init_script("localStorage.setItem('rakurs_theme', "+json.dumps(theme)+")")
    page=ctx.new_page()
    errors=[]
    page.on("pageerror",lambda error:errors.append(str(error)))
    cdp=ctx.new_cdp_session(page)
    cdp.send("Performance.enable")
    start=time.perf_counter()
    page.goto(f"http://127.0.0.1:{server.server_port}/",wait_until="load")
    fixture.wait_rendered(page)
    page.wait_for_selector(".rv7-monitor-comet-head",state="attached")
    ready_ms=(time.perf_counter()-start)*1000
    paths=[urlsplit(path).path for method,path in server.calls if method=="GET"]
    boot_calls=len(paths)
    twin_calls=sum(p in {"/api/v1/parallel","/api/v1/parallel/latest","/api/v1/parallel/snapshot"} for p in paths)
    a=metrics(cdp)
    # Real animation, no forced synthetic frames: same duration and viewport.
    frame=page.evaluate("""()=>new Promise(resolve=>{let first=0,last=0,deltas=[];function tick(t){if(!first){first=t;last=t;}else{deltas.push(t-last);last=t;}if(t-first>=1600){resolve({frames:deltas.length,ms:t-first,p95:deltas.slice().sort((a,b)=>a-b)[Math.ceil(deltas.length*.95)-1]});return;}requestAnimationFrame(tick);}requestAnimationFrame(tick);})""")
    b=metrics(cdp)
    animation_task_ms=(b.get("TaskDuration",0)-a.get("TaskDuration",0))*1000
    # Archive slider selects actual stored samples; no synthetic interpolated values.
    slider=page.get_by_label("Час архівного запису")
    slider.scroll_into_view_if_needed()
    a=metrics(cdp)
    start=time.perf_counter()
    page.evaluate("""async()=>{const s=document.querySelector('input[aria-label="Час архівного запису"]');const max=Number(s.max);for(let i=0;i<12;i++){s.value=String(i%2?max:0);s.dispatchEvent(new Event('input',{bubbles:true}));await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));}}""")
    cursor_ms=(time.perf_counter()-start)*1000
    b=metrics(cdp)
    cursor_task_ms=(b.get("TaskDuration",0)-a.get("TaskDuration",0))*1000
    start=time.perf_counter()
    page.evaluate("location.hash='#/trends'")
    page.wait_for_selector(".trend-card .product-echarts[data-engine=echarts]")
    page.wait_for_function("document.querySelectorAll('.trend-card .product-echarts[data-engine=echarts]').length>=4")
    trends_ms=(time.perf_counter()-start)*1000
    chart_count=page.evaluate("RakursProductCharts.diagnostics().instances")
    page.evaluate("location.hash='#/system'")
    page.wait_for_selector(".product-health")
    page.wait_for_function("RakursProductCharts.diagnostics().instances===0")
    cdp.send("HeapProfiler.collectGarbage")
    final=metrics(cdp)
    assert not errors,errors
    report={"ready_ms":ready_ms,"boot_api_gets":boot_calls,"twin_api_gets":twin_calls,
            "animation_task_ms_per_second":animation_task_ms/(frame["ms"]/1000),
            "raf_frames_per_second":frame["frames"]/(frame["ms"]/1000),
            "raf_p95_ms":frame["p95"],"cursor_elapsed_ms":cursor_ms,"cursor_task_ms":cursor_task_ms,
            "trends_ready_ms":trends_ms,"trend_chart_instances":chart_count,
            "heap_after_disposal_bytes":final.get("JSHeapUsedSize"),"dom_nodes_after_disposal":final.get("Nodes"),
            "chart_instances_after_disposal":page.evaluate("RakursProductCharts.diagnostics().instances")}
    ctx.close()
    return report


def soak(browser,server,root,label):
    fixture.STATIC=root/"deploy/rakurs/standalone/static"
    fixture.TEMPLATES=root/"deploy/rakurs/standalone/templates"
    fixture.TEMPLATE=Environment(loader=FileSystemLoader(str(fixture.TEMPLATES)),autoescape=True).get_template("index.html")
    context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
    page=context.new_page()
    errors=[]
    page.on("pageerror",lambda error:errors.append(str(error)))
    cdp=context.new_cdp_session(page)
    cdp.send("Performance.enable")
    page.goto(f"http://127.0.0.1:{server.server_port}/#/trends",wait_until="load")
    samples=[]
    page.evaluate("window.__soakWeak=[]")
    for n in range(20):
        page.evaluate("location.hash='#/trends'")
        # Poll primitives and dispose handles to avoid harness-induced retention.
        page.wait_for_function("""()=>!!document.querySelector(".trend-card .product-echarts[data-engine=echarts]")""").dispose()
        page.wait_for_function("document.querySelectorAll('.trend-card .product-echarts[data-engine=echarts]').length>=4").dispose()
        page.evaluate("()=>{window.__soakWeak.push(new WeakRef(document.querySelector('.trend-card .product-echarts')));location.hash='#/system';}")
        page.wait_for_function("""()=>!!document.querySelector(".product-health")""").dispose()
        page.wait_for_function("RakursProductCharts.diagnostics().instances===0&&RakursProductCharts.diagnostics().pending===0").dispose()
        page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
        cdp.send("HeapProfiler.collectGarbage")
        m=metrics(cdp)
        samples.append({"cycle":n+1,"heap":m.get("JSHeapUsedSize"),"nodes":m.get("Nodes"),
                        "charts":page.evaluate("RakursProductCharts.diagnostics().instances"),
                        "pending":page.evaluate("RakursProductCharts.diagnostics().pending"),
                        "documents":m.get("Documents"),"listeners":m.get("JSEventListeners"),
                        "retained_chart_hosts":page.evaluate("window.__soakWeak.filter(x=>x.deref()!==undefined).length")})
    assert not errors,errors
    assert all(s["charts"]==0 for s in samples)
    context.close()
    return {"release":label,"cycles":samples,"first5_median_heap":statistics.median(s["heap"] for s in samples[:5]),
            "last5_median_heap":statistics.median(s["heap"] for s in samples[-5:])}


def main():
    server=fixture.TestServer()
    threading.Thread(target=server.serve_forever,daemon=True).start()
    raw=[]
    soak_results=[]
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
            try:
                for width,height,theme in [(390,844,"light"),(1440,900,"dark")]:
                    for i in range(4):
                        versions=[(BASE_LABEL,BASE),(HEAD_LABEL,HEAD)]
                        if i%2:
                            versions.reverse()
                        for label,root in versions:
                            result=run_one(browser,server,root,width,height,theme)
                            raw.append(dict(release=label,width=width,theme=theme,trial=i,**result))
                            print("BROWSER_TRIAL "+json.dumps(raw[-1]),flush=True)
                if HEAD_LABEL in {"53","54"}:
                    for label,root in ((BASE_LABEL,BASE),(HEAD_LABEL,HEAD)):
                        soak_results.append(soak(browser,server,root,label))
                        print("RAKURS_SOAK="+json.dumps(soak_results[-1]),flush=True)
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
    summary={}
    for width in (390,1440):
        subset=[r for r in raw if r["width"]==width]
        summary[str(width)]={}
        for label in (BASE_LABEL,HEAD_LABEL):
            group=[r for r in subset if r["release"]==label]
            summary[str(width)][label]={k:statistics.median([r[k] for r in group]) for k in group[0] if k not in {"release","width","theme","trial"} and group[0][k] is not None}
        # Structural improvement must hold; timings are reported, not gamed with fragile thresholds.
        assert summary[str(width)][HEAD_LABEL]["twin_api_gets"]<=summary[str(width)][BASE_LABEL]["twin_api_gets"],summary
        assert summary[str(width)][HEAD_LABEL]["chart_instances_after_disposal"]==0
    payload={"method":"4 paired runs per viewport, alternating release order; local API doubles; same runner and Chromium","raw":raw,"medians":summary,"soak":soak_results}
    (OUT/"browser-comparison.json").write_text(json.dumps(payload,indent=2))
    print("RAKURS_BROWSER_PERFORMANCE_COMPARISON="+json.dumps(summary),flush=True)


if __name__=="__main__":
    main()
