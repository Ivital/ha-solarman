#!/usr/bin/env python3
"""Browser acceptance of actual import UI against isolated API fixtures."""
import json
import threading
from urllib.parse import urlsplit
from jinja2 import Environment, FileSystemLoader
import test_rakurs_v7_app_e2e as fixture

BATCH="a"*64
PLAN="b"*64
AT="2025-01-01T12:00:00Z"


def run():
    from playwright.sync_api import sync_playwright
    env=Environment(loader=FileSystemLoader(str(fixture.TEMPLATES)),autoescape=True)
    fixture.TEMPLATE=env.get_template("index.html")
    server=fixture.TestServer()
    threading.Thread(target=server.serve_forever,daemon=True).start()
    base="http://127.0.0.1:"+str(server.server_port)
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
            for width,height in ((1440,900),(390,844)):
                ctx=browser.new_context(viewport={"width":width,"height":height},locale="uk-UA",service_workers="block")
                page=ctx.new_page()
                state={"phase":"approval","state":"waiting"}
                posts=[]
                errors=[]
                page.on("pageerror",lambda exc:errors.append(str(exc)))
                def reply(route):
                    req=route.request
                    path=urlsplit(req.url).path
                    job=dict(batch_sha256=BATCH,attempt=1,updated_utc=AT,error_code=None,
                             plan_sha256=PLAN if state["phase"]=="approval" else None,**state)
                    if path=="/api/v1/auth":
                        payload={"authenticated":True,"role":"admin","username":"fixture-admin","csrf":"fixture-only"}
                    elif path=="/api/v1/jsonl-intake/imports":
                        payload={"batches":[{"filename":"archive.jsonl","count":352,"at":AT}]}
                    elif path=="/api/v1/jsonl-intake":
                        payload={"receipts":[{"filename":"archive.jsonl","rows":352,"received_at_utc":AT,"sha256":BATCH}]}
                    elif path=="/api/v1/import-jobs":
                        payload={"jobs":[job]}
                    elif path=="/api/v1/import-jobs/"+BATCH:
                        steps=[] if state["phase"]=="approval" else [
                            {"local_day":"2025-01-01","subsystem":"site","state":"done","attempt":1},
                            {"local_day":"2025-01-01","subsystem":"mppt",
                             "state":"done" if state["phase"]=="complete" else "failed","attempt":1,
                             "error_code":None if state["phase"]=="complete" else "DERIVED_FAILED"}]
                        payload={"job":job,"steps":steps,"events":[],"next_after":None}
                    elif path.endswith("/approve") or path.endswith("/retry") or path.endswith("/enqueue"):
                        assert req.method=="POST" and req.headers["x-csrf-token"]=="fixture-only"
                        action=path.rsplit("/",1)[-1]
                        posts.append((action,req.post_data_json))
                        if action=="approve":
                            assert req.post_data_json=={"plan_sha256":PLAN}
                            state.update(phase="refresh",state="failed")
                        elif action=="retry":
                            assert req.post_data_json=={}
                            state.update(phase="refresh",state="queued")
                        payload={"job":job}
                    else:
                        route.continue_();return
                    route.fulfill(status=202 if req.method=="POST" else 200,json=payload)
                page.route("**/api/v1/**",reply)
                page.goto(base+"/#/jsonl-review",wait_until="load")
                approve=page.get_by_role("button",name="Погодити відновлення архіву")
                approve.wait_for(timeout=30000)
                assert not approve.is_enabled()
                check=page.get_by_role("checkbox",name="Підтвердити запис перевірених даних")
                check.check()
                assert approve.is_enabled()
                approve.click()
                retry=page.get_by_role("button",name="Повторити невдалі етапи")
                retry.wait_for(timeout=15000)
                assert page.get_by_text("Перераховано: 1 / 2 · Помилки: 1",exact=True).is_visible()
                assert page.locator("progress").get_attribute("value")=="1"
                retry.click()
                page.wait_for_function("()=>document.body.innerText.includes('Стан: Перерахунок · У черзі')")
                assert posts==[("approve",{"plan_sha256":PLAN}),("retry",{})],posts
                state.update(phase="complete",state="done")
                page.get_by_role("button",name="Оновити стан").click()
                page.get_by_text("Стан: Завершено",exact=True).wait_for(timeout=15000)
                assert page.get_by_text("Перераховано: 2 / 2 · Помилки: 0",exact=True).is_visible()
                assert "Завершено · Завершено" not in page.locator("body").inner_text()
                assert not errors,errors
                page.goto(base+"/#/overview",wait_until="load")
                page.wait_for_timeout(5500)
                assert len(posts)==2
                ctx.close()
                print(f"IMPORT_JOB_BROWSER_{width}=PASS")
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


if __name__=="__main__":
    run()
