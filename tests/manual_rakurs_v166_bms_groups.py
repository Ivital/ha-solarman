"""One browser login. Inspect the new BMS archive and the outstanding MPPT diagnostics."""
import argparse
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from manual_rakurs_v173_derived import BASE, check, emit, main
from manual_rakurs_v173_pv_screen import PATH, actions

CELLS="/api/v1/bms/cells"
HISTORY="/api/v1/bms/history"


def battery(page):
    with page.expect_response(lambda r:urlsplit(r.url).path==CELLS) as captured:
        page.goto(BASE+"/#/battery")
    response=captured.value
    check(response.status==200,"BMS HTTP "+str(response.status))
    data=response.json()
    query=parse_qs(urlsplit(response.url).query)
    check(query.get("scope")==["modules-v1"] and data["scope"]=="modules-v1"
          and query.get("device")==[data["device_key"]] and data["source_slot"]==1
          and data["primary_device_id"]==1 and data["module_identity_verified"] is False,"BMS source")
    check(0<=data["observed"]<=data["catalog_count"] and
          data["without_sample"]==data["catalog_count"]-data["observed"],"BMS catalog coverage")
    values=data["values"]
    groups=sorted({int(k.split("_")[1]) for k in values})
    check(groups==data["groups"] and all(1<=n<=20 for n in groups)
          and len(values)+sum(data["excluded"].values())==data["observed"],"BMS groups")
    check(all(r["quality"]=="good" and r["observed_at_utc"] and r["signal_key"]==k
              and r["value_decimal"] is not None for k,r in values.items()),"BMS records")
    page.locator(".battery-tabs").get_by_role("button",name="BMS",exact=True).click()
    page.locator(".product-bms-records > summary").click()
    box=page.locator(".product-bms-modules")
    box.wait_for()
    state="available" if groups else "excluded" if data["observed"] else "empty"
    check(box.get_attribute("data-state")==state,"BMS archive state")
    cards=box.locator(".product-bms-module")
    check(cards.evaluate_all("els=>els.map(el=>Number(el.dataset.group))")==groups,"BMS DOM groups")
    metrics=("soh","cycles","min_cell_voltage","max_cell_voltage")
    for group in groups:
        card=box.locator(f'[data-group="{group}"]')
        for name in metrics:
            displayed=card.locator(f'[data-metric="{name}"] strong').text_content().strip()
            check((displayed!="—")== (f"bms_{group}_{name}" in values),"BMS "+name)
    emit("BMS_GROUPS",source_slot=1,catalog=data["catalog_count"],without_sample=data["without_sample"],state=state,groups=groups,observed=data["observed"],
         excluded=data["excluded"],metrics={m:sum(f"bms_{n}_{m}" in values for n in groups) for m in metrics},
         module_identity_verified=False)
    return data["device_key"]


def accept(page,responses,*,bms_only=False):
    failures=[]
    history=[]
    def observed(r):
        path=urlsplit(r.url).path
        if path in (CELLS,HISTORY,PATH):
            emit("READ",path=path,http=r.status,timing=r.headers.get("server-timing"))
        if path==HISTORY and "start" in parse_qs(urlsplit(r.url).query):
            history.append(r)
    def failed(req):
        if urlsplit(req.url).path in (CELLS,HISTORY,PATH):
            emit("READ_FAILED",path=urlsplit(req.url).path,reason=req.failure)
    page.on("response",observed)
    page.on("requestfailed",failed)
    stages=("bms",) if bms_only else ("bms","pv")
    for stage in stages:
        started=monotonic()
        try:
            if stage=="bms":
                key=battery(page)
                info=page.locator(".battery-history-head button.rv7-range + span:not(:empty)")
                info.wait_for(state="attached")
                check(history and history[-1].status==200,"BMS history HTTP")
                d=history[-1].json()
                check(d["source_slot"]==1 and d["device_key"]==key and d["module_identity_verified"] is False,
                      "history master")
                check(("Група BMS " if d["peak"] else "немає одночасних") in info.text_content(),"BMS history DOM")
                emit("BMS_HISTORY",source_slot=1,peak_present=d["peak"] is not None)
            else:
                page.goto(BASE+"/#/parallel")
                page.locator(".parallel-anomalies > summary").wait_for()
                actions(page,lambda name,info:emit(name,**info))
            emit("STAGE_OK",stage=stage,elapsed_ms=round((monotonic()-started)*1000))
        except Exception as exc:
            failures.append(stage)
            emit("REVIEW",stage=stage,reason=str(exc)[:150] if isinstance(exc,ValueError) else type(exc).__name__,
                 elapsed_ms=round((monotonic()-started)*1000))
    check(not failures,"review "+",".join(failures))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--bms-only",action="store_true")
    args=parser.parse_args()
    main(lambda page,responses:accept(page,responses,bms_only=args.bms_only))
