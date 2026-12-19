"""Live browser acceptance using an existing account, no synthetic API.
Only login POST is permitted; no cookies, credentials or response bodies saved.
Screenshots contain private monitoring data: keep the output local.
"""
import argparse
import getpass
import json
import os
import re
from datetime import datetime
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit, parse_qs

from playwright.sync_api import sync_playwright

BASE="https://rakurs.zakryttya.org.ua"
TARGETS={
    "overview":".rv7 [data-node='pv1']",
    "parallel":".pair-comparison",
    "pv":".solar-tabs .solar-tab",
    "battery":".battery-history",
    "grid":".product-metric-catalog .metric",
    "load":".grid-day-head",
    "inverter":".equipment-catalog-details, .product-metric-catalog .metric",
    "trends":".trend-card",
    "history":".history-workspace",
    "archive":".history-workspace",
    "events":".events-list",
    "modbus":".modbus-table tbody tr",
    "registers":".register-row",
    "settings":".settings-panel",
    "system":".kv",
}

def emit(label, data):
    print(label,json.dumps(data,ensure_ascii=False),flush=True)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode",choices=("desktop","mobile","both"),default="both")
    parser.add_argument("--day",default="2026-12-06")
    parser.add_argument("--routes",nargs="+",choices=list(TARGETS),default=list(TARGETS))
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--channel",choices=("chrome","msedge"))
    parser.add_argument("--matrix",action="store_true",help="V173 desktop controls and numerical API/chart/CSV checks")
    parser.add_argument("--follow-up",action="store_true",help="V173 desktop checks for remaining routes and aligned history only")
    parser.add_argument("--comparison",action="store_true",help="V173 mobile paired overview and inverter comparison")
    parser.add_argument("--mppt",action="store_true",help="V173 installed MPPTs, cursor and historical P/U/I exports")
    parser.add_argument("--pv-screen",action="store_true",help="V173 daily PV sums, MPPT screening and quantization")
    args=parser.parse_args()
    if args.pv_screen:
        if args.follow_up or args.matrix or args.comparison or args.mppt or args.routes!=list(TARGETS):
            parser.error("--pv-screen runs the parallel page only")
        import manual_rakurs_v173_pv_screen as pv_screen
        args.matrix=True
        args.mode="desktop"
        args.routes=["parallel"]
    if args.mppt:
        if args.follow_up or args.matrix or args.comparison or args.routes!=list(TARGETS):
            parser.error("--mppt runs its own desktop route set")
        import manual_rakurs_v173_mppt as mppt
        args.matrix=True
        args.mode="desktop"
        args.routes=["pv","trends"]
    if args.comparison:
        if args.follow_up or args.matrix or args.routes!=list(TARGETS):
            parser.error("--comparison runs its own mobile route set")
        import manual_rakurs_v173_comparison as comparison
        args.matrix=True
        args.mode="mobile"
        args.routes=["overview","trends"]
    if args.follow_up:
        args.matrix=True
        args.mode="desktop"
        if args.routes==list(TARGETS):
            args.routes=["overview","events","settings","system","trends"]
    if args.matrix:
        if args.mode!="desktop" and not args.comparison:
            parser.error("--matrix requires --mode desktop")
        import manual_rakurs_v173_controls as controls
    datetime.strptime(args.day,"%Y-%m-%d")
    os.umask(0o077)
    args.out.mkdir(mode=0o700,parents=True,exist_ok=False)
    failures=[]
    results=[]
    with sync_playwright() as p:
        # Explicitly retain Chromium's sandbox. Never ignore TLS errors.
        browser=p.chromium.launch(headless=True,chromium_sandbox=True,
                                  **({"channel":args.channel} if args.channel else {}))
        viewport={"width":390,"height":844} if args.comparison else {"width":1440,"height":900}
        context=browser.new_context(viewport=viewport,is_mobile=args.comparison,has_touch=args.comparison,
                    locale="uk-UA",timezone_id="Europe/Kyiv",service_workers="block")
        page=context.new_page()
        page.set_default_timeout(10000)
        auth={"login":True}
        blocked=[]
        errors=[]
        requests=[]
        aborted=[]
        pending={}
        responses=[]
        def forget(req):
            pending.pop(req,None)
        def path(url):
            return urlsplit(url).path
        def local(url):
            u=urlsplit(url)
            return u.scheme=="https" and u.netloc=="rakurs.zakryttya.org.ua"
        def guard(route):
            req=route.request
            if not local(req.url):
                blocked.append({"kind":"external","host":urlsplit(req.url).hostname})
                route.abort()
            elif req.method in ("GET","HEAD") or (auth["login"] and req.method=="POST" and path(req.url)=="/login"):
                route.continue_()
            else:
                blocked.append({"kind":"write","method":req.method,"path":path(req.url)})
                route.abort()
        def on_request(req):
            if local(req.url) and path(req.url).startswith("/api/"):
                pending[req]={"path":path(req.url),"args":{k:v for k,v in parse_qs(urlsplit(req.url).query).items() if k in {"key","hours","anchor","resolution","format","net","day","start","end"}},"started":monotonic()}
        def on_response(resp):
            if local(resp.url):
                target=path(resp.url)
                if args.matrix:
                    if args.mppt:
                        if target in (mppt.MPPT,mppt.PROFILE,mppt.API,mppt.ALIGNED,mppt.FRAME):
                            responses.append(resp)
                    elif (args.follow_up or args.comparison) and target==controls.ALIGNED:
                        q=parse_qs(urlsplit(resp.url).query)
                        if q.get("method")==["aligned-v1"] and q.get("net")==["1"]:
                            responses.append(resp)
                    elif args.comparison and target==comparison.API:
                        responses.append(resp)
                    elif not (args.follow_up or args.comparison) and target==controls.HISTORY:
                        responses.append(resp)
                if target.startswith("/api/"):
                    requests.append({"path":target,"status":resp.status,
                                     "timing":resp.headers.get("server-timing"),
                                     "net":parse_qs(urlsplit(resp.url).query).get("net"),
                                     "day":parse_qs(urlsplit(resp.url).query).get("day"),
                                     "grid_state":parse_qs(urlsplit(resp.url).query).get("grid_state")})
                if resp.status>=400:
                    errors.append({"kind":"http","path":target,"status":resp.status,
                                   "args":{k:v for k,v in parse_qs(urlsplit(resp.url).query).items() if k in {"key","hours","anchor","resolution","format","net","day","start","end"}}})
                if target.startswith("/api/") and resp.status in (301,302,303,307,308):
                    errors.append({"kind":"api_redirect","path":target,"status":resp.status})
        def on_failed(req):
            forget(req)
            if not local(req.url):return
            if "ERR_ABORTED" in (req.failure or ""):
                aborted.append(path(req.url))
            else:
                errors.append({"kind":"network","path":path(req.url),"failure":req.failure})
        context.route("**/*",guard)
        page.on("request",on_request)
        page.on("response",on_response)
        page.on("requestfinished",forget)
        page.on("requestfailed",on_failed)
        page.on("pageerror",lambda err:errors.append({"kind":"javascript","message":str(err)[:240]}))
        try:
            page.goto(BASE+"/login",wait_until="domcontentloaded")
            page.locator("#username").fill(input("RAKURS username: ").strip())
            page.locator("#password").fill(getpass.getpass("RAKURS password: "))
            page.locator("#mfa_code").fill(getpass.getpass("MFA code (Enter if disabled): ").strip())
            with page.expect_response(lambda r:local(r.url) and path(r.url)=="/login" and r.request.method=="POST",timeout=15000) as login_result:
                page.locator("form[action='/login'] button[type=submit]").click()
            auth["login"]=False
            status=login_result.value.status
            emit("LOGIN_HTTP_STATUS",status)
            if status!=303:
                result={"status":status,"reason":"login rejected; no retry"}
                (args.out/"report.json").write_text(json.dumps(result),encoding="utf-8")
                emit("LOGIN_REVIEW_REQUIRED",result)
                raise SystemExit(2)
            page.wait_for_url(BASE+"/",timeout=15000)
            page.locator("#content").wait_for(state="attached",timeout=15000)
            page.locator("#nav a[href='#/overview']").wait_for(state="attached",timeout=15000)
            assert urlsplit(page.url).path=="/","Login unsuccessful"
            errors.clear()
            started=monotonic()
            def settle(budget=8):
                stop=monotonic()+budget
                quiet=None
                while monotonic()<stop:
                    page.wait_for_timeout(100)
                    if pending:
                        quiet=None
                    else:
                        quiet=quiet or monotonic()
                        if monotonic()-quiet>=0.45:return True
                return False
            def theme(value):
                if page.locator("body").get_attribute("data-theme")!=value:
                    page.locator("#theme-toggle").click()
                page.wait_for_function("v=>document.body.dataset.theme===v",arg=value)
            modes=[("desktop",1440,900,"light"),("mobile",390,844,"dark")]
            for mode,width,height,color in modes:
                if args.mode not in ("both",mode):continue
                page.set_viewport_size({"width":width,"height":height})
                theme(color)
                for route in args.routes:
                    selector=TARGETS[route]
                    if monotonic()-started>(300 if args.matrix else 240):
                        failures.append({"mode":mode,"route":route,"reason":"overall audit budget reached"})
                        break
                    t=monotonic()
                    e0,r0,a0=len(errors),len(requests),len(aborted)
                    problems=[]
                    checks=[]
                    observed=[]
                    def record(label,details):
                        checks.append({"check":label,**details})
                    settled=False
                    ready_ms=None
                    try:
                        # Fresh document avoids accidentally accepting detached
                        # content from an earlier asynchronous route.
                        # One actual navigation (not hash navigation followed by reload).
                        # Detach prior document before clearing its request accounting.
                        page.goto("about:blank",wait_until="load",timeout=5000)
                        pending.clear()
                        responses.clear()
                        nav_start=monotonic()
                        page.goto(BASE+"/#/"+route,wait_until="domcontentloaded",timeout=12000)
                        page.wait_for_function("r=>document.body.dataset.route===r",arg=route)
                        page.locator("#content "+selector).first.wait_for(state="attached")
                        if route=="overview":
                            page.locator(".rv7 [data-node='pv2']").first.wait_for(state="attached")
                            page.locator(".rv7-echarts[data-engine=echarts]").first.wait_for(state="attached")
                        if args.follow_up and route=="trends":
                            controls.plot_timing(page,24,0,record)
                        settled=settle()
                        ready_ms=round((monotonic()-t)*1000)
                        if not settled:problems.append({"kind":"pending_api","requests":[{**v,"age_ms":round((monotonic()-v["started"])*1000)} for v in pending.values()]})
                        if args.matrix:
                            observed=controls.inventory(page)
                            (args.out/f"controls-{route}.json").write_text(json.dumps(observed,ensure_ascii=False,indent=2),encoding="utf-8")
                            if args.pv_screen:
                                pv_screen.actions(page,record)
                            elif args.mppt:
                                mppt.actions(page,route,responses,record)
                            elif args.comparison:
                                comparison.actions(page,route,responses,record)
                            else:
                                controls.actions(page,route,args.day,responses,record,nav_start,args.follow_up)
                            if checks and not settle(12):
                                problems.append({"kind":"pending_after_actions"})
                        if route=="load" and not args.matrix:
                            # Use the actual, exact heading and a scoped date input.
                            # A second grid-day-head may exist in equipment diagnostics.
                            head=page.locator("#content .grid-day-head").filter(
                                has=page.get_by_role("heading",name="Профіль навантаження",exact=True))
                            field=head.locator(".grid-day-controls input[type=date]")
                            field.wait_for(state="visible")
                            assert head.count()==1 and field.count()==1
                            def main_profile(r):
                                q=parse_qs(urlsplit(r.url).query)
                                return (local(r.url) and path(r.url)=="/api/v1/load/profile"
                                        and q.get("net")==["1"] and q.get("day")==[args.day]
                                        and "grid_state" not in q)
                            if field.input_value()!=args.day:
                                with page.expect_response(main_profile,timeout=10000) as profile:
                                    field.fill(args.day)
                                assert profile.value.status==200
                                payload=profile.value.json()
                                assert payload["method"]=="common_full_5min_means_complete_hour_v1"
                                assert payload["scope"]=="common_eight_stream_estimate"
                                assert payload["estimated"] is True and payload["aggregation_verified"] is False
                            assert field.input_value()==args.day
                            assert settle(), "Pending API after load date change"
                            page.locator(".load-body .product-echarts[data-engine=echarts]").first.wait_for(state="visible")
                            assert page.locator(".load-body").get_by_role("button",name="Відкрити в архіві",exact=True).is_disabled()
                            assert page.locator(".load-week .load-hour").count()==168
                            assert any(q["path"]=="/api/v1/load/profile" and q["status"]==200 and q["net"]==["1"] and q["day"]==[args.day] and q["grid_state"] is None for q in requests[r0:])
                        if route=="overview" and not args.matrix:
                            theme("dark" if color=="light" else "light")
                            page.screenshot(path=str(args.out/f"{mode}-{route}-alternate.png"),timeout=5000)
                            theme(color)
                            if mode=="mobile":
                                page.locator("#mobile-more").click()
                                sheet=page.locator("#mobile-pages")
                                assert sheet.is_visible() and sheet.locator("a[data-route]:visible").count()==15
                                assert sheet.locator("input,[role=searchbox]").count()==0
                                page.keyboard.press("Escape")
                                assert not sheet.is_visible()
                                grid=page.locator(".rv7-mobile [data-node=grid]")
                                grid.scroll_into_view_if_needed()
                                grid.click()
                                page.get_by_role("button",name="Деталі · Мережа").click()
                                panel=page.locator(".rv7-panel")
                                panel.wait_for(state="visible")
                                page.wait_for_timeout(250)
                                bounds=panel.bounding_box()
                                geometry=panel.evaluate("""el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);return {rect:{x:r.x,y:r.y,width:r.width,height:r.height,bottom:r.bottom},viewport:{width:innerWidth,height:innerHeight,visualHeight:visualViewport?.height,offsetTop:visualViewport?.offsetTop},css:{position:s.position,boxSizing:s.boxSizing,maxHeight:s.maxHeight,transform:s.transform,bottom:s.bottom},scrollY:scrollY}}""")
                                emit("MOBILE_DIALOG_GEOMETRY",geometry)
                                page.screenshot(path=str(args.out/"mobile-grid-dialog.png"),timeout=5000)
                                if not bounds or bounds["y"]<-1 or bounds["y"]+bounds["height"]>geometry["viewport"]["height"]+1:
                                    problems.append({"kind":"dialog_outside_viewport","geometry":geometry})
                                panel.get_by_role("button",name="Закрити деталі").click()
                                assert not page.locator(".rv7-dialog-root").count()
                        overflow=page.evaluate("document.documentElement.scrollWidth-window.innerWidth")
                        if overflow>2:problems.append(f"horizontal overflow {overflow}px")
                        if page.locator("body").get_attribute("data-theme")!=color:problems.append("wrong theme")
                        if page.locator("#content").inner_text().strip()=="":problems.append("empty content")
                        if page.locator("#content").get_by_text(re.compile(r"^(Профіль навантаження недоступний|Огляд тимчасово недоступний|MySQL недоступна)\.?$")).count():
                            problems.append("explicit data failure")
                    except Exception as exc:
                        problems.append(type(exc).__name__+": "+(str(exc).splitlines() or [repr(exc)])[0][:200])
                    try:
                        page.screenshot(path=str(args.out/f"{mode}-{route}-{color}.png"),timeout=5000)
                    except Exception as exc:
                        problems.append("screenshot: "+type(exc).__name__)
                    problems.extend(errors[e0:])
                    item={"mode":mode,"route":route,"theme":color,"settled":settled,
                          "navigation_ready_ms":ready_ms,
                          "elapsed_ms":round((monotonic()-t)*1000),"api_responses":len(requests)-r0,
                          "problems":problems}
                    if args.matrix:
                        item.update(aborted_paths=aborted[a0:],observed_controls=len(observed),checks=checks,
                                    endpoints=sorted({q["path"] for q in requests[r0:]}))
                        (args.out/f"result-{route}.json").write_text(json.dumps(item,ensure_ascii=False,indent=2),encoding="utf-8")
                    results.append(item)
                    emit("BROWSER_ROUTE",item)
                    if problems:failures.append(item)
            expected=len(args.routes)*(2 if args.mode=="both" else 1)
            summary={"tested":len(results),"expected":expected,
                     "failures":failures,"blocked":blocked,"aborted_requests":len(aborted),
                     "all_network_errors":errors,
                     "elapsed_seconds":round(monotonic()-started,2)}
            if args.matrix:
                summary.update(G7="OPEN",aborted_paths=aborted,observed_controls=sum(item["observed_controls"] for item in results),
                               routes_with_checks=[item["route"] for item in results if item["checks"]],
                               routes_without_checks=[item["route"] for item in results if not item["checks"]])
            (args.out/"report.json").write_text(json.dumps({"summary":summary,"routes":results,"api":requests},ensure_ascii=False,indent=2),encoding="utf-8")
            emit("BROWSER_SUMMARY",summary)
            passed=len(results)==expected and not failures and not errors and not any(x["kind"]=="write" for x in blocked)
            if args.matrix and blocked:
                passed=False
            label="V173_PV_SCREEN" if args.pv_screen else "V173_MPPT" if args.mppt else "V173_COMPARISON" if args.comparison else "V173_FOLLOW_UP" if args.follow_up else "V173_MATRIX" if args.matrix else "V98_2_LIVE_BROWSER"
            print(label+"="+("PASS" if passed else "REVIEW_REQUIRED"),flush=True)
            if not passed:raise SystemExit(1)
        finally:
            context.close()
            browser.close()

if __name__=="__main__":
    main()
