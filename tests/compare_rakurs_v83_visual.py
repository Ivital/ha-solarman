#!/usr/bin/env python3
"""V82/V83 matched Chromium screenshot evidence, local deterministic fixtures.
Images are evidence for human visual acceptance, not a visual quality PASS.
"""
import argparse
import json
from pathlib import Path
import threading
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright
import test_rakurs_v7_app_e2e as fixture

TARGETS = {
    "overview": ".rv7 [data-node=pv1]",
    "pv": ".solar-tabs .solar-tab",
    "battery": ".battery-history .battery-plots .product-timeseries",
    "grid": ".product-metric-catalog .metric",
    "load": ".product-metric-catalog .metric",
    "inverter": ".equipment-catalog-details, .product-metric-catalog .metric",
    "parallel": ".pair-comparison .product-timeseries",
    "trends": ".trend-card .product-timeseries",
    "history": ".history-workspace .product-timeseries",
    "archive": ".history-workspace .product-timeseries",
    "events": ".events-list",
    "modbus": ".modbus-table tbody tr",
    "registers": ".register-row",
    "system": ".kv",
    "settings": ".settings-panel",
}
VIEWPORTS=((390,844),(1440,900))

def capture(browser,server,root,release,output):
    fixture.STATIC=root/"deploy/rakurs/standalone/static"
    fixture.TEMPLATES=root/"deploy/rakurs/standalone/templates"
    env=Environment(loader=FileSystemLoader(str(fixture.TEMPLATES)),autoescape=True)
    fixture.TEMPLATE=env.get_template("index.html")
    fixture.PAGE_TEMPLATES.update({name:env.get_template(name+".html") for name in ("login","deye_server")})
    origin=f"http://127.0.0.1:{server.server_port}"
    records=[]
    for width,height in VIEWPORTS:
        for theme in ("light","dark"):
            context=browser.new_context(viewport={"width":width,"height":height},locale="uk-UA",
                timezone_id="Europe/Kyiv",reduced_motion="reduce",service_workers="block")
            context.add_init_script("if (location.origin === "+json.dumps(origin)+") localStorage.setItem('rakurs_theme',"+json.dumps(theme)+")")
            context.route("**/*",lambda r:r.continue_() if urlsplit(r.request.url).netloc==urlsplit(origin).netloc else r.abort())
            page=context.new_page()
            errors=[]
            page.on("pageerror",lambda e:errors.append(str(e)))
            try:
                for route,selector in TARGETS.items():
                    page.goto("about:blank",wait_until="load")
                    page.goto(origin+"/#/"+route,wait_until="load")
                    page.wait_for_function("(r)=>document.body.dataset.route===r",arg=route)
                    print(f"CAPTURE {release} {width} {theme} {route}",flush=True)
                    if route=="overview":
                        fixture.wait_rendered(page)
                        page.locator("#content .rv7 [data-node=pv1]:visible").first.wait_for(timeout=20000)
                    else:
                        page.locator("#content "+selector+":visible").first.wait_for(timeout=20000)
                    nav=page.locator("#content .solar-tabs")
                    buttons=nav.locator("button[aria-controls]") if nav.count() else None
                    tabs=buttons.evaluate_all("els=>els.map(e=>({id:e.getAttribute('aria-controls'),label:e.textContent.trim()}))") if buttons is not None else []
                    for index in range(max(1,len(tabs))):
                        key="default" if index==0 else tabs[index]["id"]
                        label=tabs[index]["label"] if tabs else "Default"
                        if index:
                            buttons.nth(index).click()
                            page.locator("#"+key).wait_for(state="visible")
                            if key.endswith("-technical"):
                                page.locator("#"+key+" .product-metric-catalog .metric:visible").first.wait_for(timeout=20000)
                        page.evaluate("()=>window.scrollTo(0,0)")
                        page.evaluate("()=>document.fonts.ready")
                        page.wait_for_timeout(300)
                        assert not errors,(release,route,key,errors)
                        assert page.evaluate("document.body.dataset.theme")==theme
                        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+2"),(release,route,key,width,theme)
                        folder=output/release/str(width)/theme
                        folder.mkdir(parents=True,exist_ok=True)
                        stem=route+"--"+key
                        view=folder/(stem+"--viewport.png")
                        full=folder/(stem+"--full.png")
                        page.screenshot(path=str(view),animations="disabled")
                        page.screenshot(path=str(full),full_page=True,animations="disabled")
                        print(f"CAPTURED {release} {width} {theme} {route} {key}",flush=True)
                        records.append({"release":release,"width":width,"height":height,"theme":theme,"route":route,
                          "pane":key,"label":label,"viewport":str(view.relative_to(output)),"full":str(full.relative_to(output)),
                          "document_height":page.evaluate("document.documentElement.scrollHeight")})
            finally:context.close()
    return records

def pair_images(output,base,current):
    index={(r["width"],r["theme"],r["route"],r["pane"]):r for r in base}
    report=[]
    for item in current:
        key=tuple(item[k] for k in ("width","theme","route","pane"))
        old=index.get(key)
        match="exact-pane"
        assert old is not None,("unexpected new workspace",key)
        folder=output/"pairs"/str(item["width"])/item["theme"]
        folder.mkdir(parents=True,exist_ok=True)
        target=folder/(item["route"]+"--"+item["pane"]+".png")
        with Image.open(output/old["viewport"]) as a,Image.open(output/item["viewport"]) as b:
            sheet=Image.new("RGB",(a.width+b.width,max(a.height,b.height)+30),"#202733")
            draw=ImageDraw.Draw(sheet)
            draw.text((8,8),"V82 | "+old["pane"],fill="white")
            draw.text((a.width+8,8),"V83 | "+item["pane"],fill="white")
            sheet.paste(a.convert("RGB"),(0,30));sheet.paste(b.convert("RGB"),(a.width,30))
            sheet.save(target)
        report.append({"baseline":old,"candidate":item,"match":match,"pair":str(target.relative_to(output)),
                       "height_delta":item["document_height"]-old["document_height"]})
    return report

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline",type=Path)
    parser.add_argument("candidate",type=Path)
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    server=fixture.TestServer()
    worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
            try:
                old=capture(browser,server,args.baseline.resolve(),"v82",args.output)
                new=capture(browser,server,args.candidate.resolve(),"v83",args.output)
            finally:browser.close()
        assert sum(r["pane"]=="default" for r in old)==60
        assert sum(r["pane"]=="default" for r in new)==60
        assert len(new)==len(old)==92,(len(old),len(new),"expected same V82 layout: 15 routes plus 8 extra panes x 4")
        assert {(r["route"],r["pane"],r["width"],r["theme"],r["label"]) for r in old}=={(r["route"],r["pane"],r["width"],r["theme"],r["label"]) for r in new}
        pairs=pair_images(args.output,old,new)
        (args.output/"comparison.json").write_text(json.dumps({"scope":"local identical API fixtures; default disclosure state; viewport and full-page images; manual visual review required","baseline":old,"candidate":new,"pairs":pairs},ensure_ascii=False,indent=2),encoding="utf-8")
        print(f"RAKURS_V83_SCREENSHOT_EVIDENCE=COMPLETE BASELINE={len(old)} CANDIDATE={len(new)} PAIRS={len(pairs)}")
    finally:
        server.shutdown();server.server_close();worker.join(timeout=5)

if __name__=="__main__":
    main()
