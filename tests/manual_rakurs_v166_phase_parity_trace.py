"""Read-only diagnostic of installed phase DOM vs the exact site API response.

No new HTTP queries: capture the requests issued by the existing routes.
A missing/stale group is checked for correct suppression, NOT accepted as
a successful numeric comparison. Trace both routes even if one is incomplete.
"""
from datetime import datetime, timezone
from decimal import Decimal as D, InvalidOperation
from urllib.parse import urlsplit, parse_qs
from manual_rakurs_v173_derived import BASE, API, check, emit, main

EXPECTED={"load":{(1,"load_consumption"),(1,"output"),(2,"load_consumption"),(2,"output"),(2,"ups")},
          "grid":{(2,"grid"),(2,"internal_ct")}}
EPS=D("0.000000001")


def number(value):
    try:
        if value is None or isinstance(value,bool) or value=="":
            return None
        n=D(str(value))
        return n if n.is_finite() else None
    except (InvalidOperation,ValueError,TypeError):
        return None


def millis(value):
    try:
        dt=datetime.fromisoformat(value.replace("Z","+00:00"))
        if dt.tzinfo is None:
            dt=dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp()*1000)
    except (ValueError,TypeError,AttributeError,OverflowError):
        return None


def expected_group(site,slot,name,now):
    out={"state":"incomplete","count":0,"expected":4,"sum":None,"total":None,"residual":None,"at":None}
    if site.get("state")!="available" or site.get("contract_version")!=1 or not site.get("batch_id"):
        return out
    devices=[d for d in site.get("devices",[]) if d.get("slot")==slot]
    if len(devices)!=1:
        return out
    g=devices[0].get("groups",{}).get(name) or {}
    records=[*(g.get("phases") or []),g.get("total")]
    valid=lambda r:isinstance(r,dict) and r.get("unit")=="W" and number(r.get("value")) is not None and r.get("frame_id") is not None and millis(r.get("observed_at_utc")) is not None
    out["count"]=sum(valid(r) for r in records)
    out["records"]=[None if not isinstance(r,dict) else {k:r.get(k) for k in ("field_key","frame_id","observed_at_utc","value","unit")} for r in records]
    out["same_frame"]=g.get("same_frame")
    if len(records)!=4 or out["count"]!=4:
        return out
    stamp=records[0]["observed_at_utc"]
    if g.get("same_frame") is not True or any(r["frame_id"]!=records[0]["frame_id"] or r["observed_at_utc"]!=stamp for r in records):
        out["state"]="unaligned"
        return out
    ts=millis(stamp)
    if ts>now+1000 or now-ts>120000:
        out["state"]="stale"
        return out
    total=number(records[3]["value"])/1000
    summed=sum(number(r["value"]) for r in records[:3])/1000
    check(g.get("physical_boundary_verified") is False,"physical scope")
    check(number(g.get("phase_sum_w"))==summed*1000,"API sum")
    check(number(g.get("phase_residual_w"))==(total-summed)*1000,"API residual sign")
    out.update(state="available",sum=summed,total=total,residual=summed-total,at=stamp)
    return out


def matches(row,want):
    if row.get("phaseState")!=want["state"]:
        return False
    if want["state"]!="available":
        return all(k not in row for k in ("phaseSum","phaseTotal","phaseResidual","phaseAt"))
    return (row.get("phaseAt")==want["at"] and all(
        number(row.get("phase"+k.capitalize())) is not None and
        abs(number(row["phase"+k.capitalize()])-want[k])<=EPS for k in ("sum","total","residual")))


def trace(page,route):
    captured=[]
    def collect(response):
        u=urlsplit(response.url)
        if u.path==API and parse_qs(u.query).get("site")==["1"]:
            captured.append(response)
    page.on("response",collect)
    try:
        page.goto(BASE+"/#/"+route)
        box=page.locator(".phase-summary .phase-diagnostics")
        box.locator("[data-phase-branch]").first.wait_for(state="attached")
        # Read all rows and their parent attributes in one browser evaluation.
        dom=box.evaluate("""el=>({now:Date.now(),batch:el.dataset.batch||"",
          localState:el.dataset.phaseResidualState||"",localLabel:el.textContent.includes("не доказ спільного кадру"),
          rows:[...el.querySelectorAll('[data-phase-branch]')].map(r=>({...r.dataset,text:r.textContent}))})""")
        keys={(int(r["phaseBranch"]),r["phaseGroup"]) for r in dom["rows"]}
        check(keys==EXPECTED[route] and len(dom["rows"])==len(keys),"DOM inventory "+route)
        if route=="load":
            check(dom["localLabel"],"independent local report label")
        emit("PHASE_DOM",route=route,**dom)
        candidates=[]
        for response in captured:
            if response.status!=200:
                emit("PHASE_HTTP",route=route,status=response.status)
                continue
            try:
                data=response.json()
            except Exception as exc:
                emit("PHASE_HTTP",route=route,status=response.status,body_error=type(exc).__name__)
                continue
            p=data.get("paired_snapshot") or {}
            site=data.get("site_measurement") or {}
            accepted=(data.get("data_source")=="mysql" and p.get("state")=="available" and
                      p.get("wire_verified") is True and site.get("batch_id")==p.get("batch_id") and
                      bool(site.get("batch_id")))
            actual_site=site if accepted else {}
            report=[(row,expected_group(actual_site,int(row["phaseBranch"]),row["phaseGroup"],dom["now"]))
                    for row in dom["rows"]]
            parity=[matches(row,want) for row,want in report]
            batch=site.get("batch_id")
            emit("PHASE_API_CANDIDATE",route=route,status=response.status,paired_state=p.get("state"),
                 paired_reason=p.get("reason"),paired_batch=p.get("batch_id"),site_state=site.get("state"),
                 site_reason=site.get("reason"),site_batch=batch,contract=site.get("contract_version"),
                 accepted_by_client=accepted,matched_rows=sum(parity),total_rows=len(parity))
            for (row,want),ok in zip(report,parity):
                emit("PHASE_GROUP",route=route,slot=row["phaseBranch"],group=row["phaseGroup"],
                     api=want,dom_state=row.get("phaseState"),dom_at=row.get("phaseAt"),match=ok)
            # A nonempty DOM batch must agree. Otherwise at least one numeric
            # row must anchor the response by timestamp AND value.
            anchored=(dom["batch"]==batch if dom["batch"] else
                      any(ok and want["state"]=="available" for (_,want),ok in zip(report,parity)))
            if accepted and anchored and all(parity):
                candidates.append((batch,report,actual_site))
        if not candidates:
            emit("PHASE_ROUTE",route=route,state="unmatched_or_unavailable",responses=len(captured))
            return 0,False
        batch,report,site=candidates[-1]
        numeric=sum(want["state"]=="available" for _,want in report)
        if route=="grid":
            primary=expected_group(site,1,"grid",dom["now"])
            check(dom["localState"]==primary["state"],"MASTER Grid state")
        emit("PHASE_ROUTE",route=route,state="matched",batch=batch,
             numeric_rows=numeric,rows=len(report),unavailable_rows=len(report)-numeric,physical_verified=False)
        return numeric,numeric==len(report) and (route!="grid" or dom["localState"]=="available")
    finally:
        page.remove_listener("response",collect)


def accept(page,_responses):
    count=0
    complete=True
    for route in ("load","grid"):
        try:
            numeric,ok=trace(page,route)
            count+=numeric
            complete=complete and ok
        except Exception as exc:
            complete=False
            emit("PHASE_TRACE_ERROR",route=route,error_type=type(exc).__name__,detail=str(exc)[:200])
    emit("PHASE_TRACE_SUMMARY",numeric_rows=count,expected_rows=7,complete=complete)
    check(complete and count==7,"phase numeric parity incomplete; inspect PHASE_GROUP and PHASE_API_CANDIDATE")


if __name__=="__main__":
    main(accept)
    print("V166_PHASE_SOURCE_LIVE=PASS G7=OPEN")
