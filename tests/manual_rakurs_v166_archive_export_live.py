"""Authenticated one-window archive acceptance. No equipment commands or writes."""
import csv
import json
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode
from manual_rakurs_v173_derived import BASE,check,emit,main

START="2026-12-11T10:00:00.000Z"
END="2026-12-11T12:00:00.000Z"
# The current range editor includes the final selected millisecond.
API_END="2026-12-11T12:00:00.000999Z"
SERIES=[("deye_inverter_1","pv_power"),("deye_inverter_2","pv_power"),
        ("deye_inverter_1","battery_soc")]

def stamp(value):
    from datetime import datetime,timezone
    return datetime.fromisoformat(value.replace("Z","+00:00")).astimezone(timezone.utc).isoformat(timespec="microseconds")

def number(value):
    return None if value is None or value=="" else Decimal(str(value))

def read_csv(download):
    with Path(download.path()).open(encoding="utf-8-sig",newline="") as stream:
        return list(csv.DictReader(stream))

def accept(page,_):
    query=[("a",START),("b",END)]+[("s",d+"/"+k) for d,k in SERIES]
    page.goto(BASE+"/#/archive?"+urlencode(query))
    work=page.locator(".archive-workbench")
    work.locator(".period-reading").wait_for()
    check(work.locator(".archive-series-summary > div").count()==len(SERIES),"archive series")
    raw={}
    plotted={}
    for device,key in SERIES:
        path=BASE+"/api/v1/history/range?"+urlencode(dict(device=device,key=key,start=START,end=API_END))
        before=None
        while True:
            r=page.context.request.get(path+("&"+urlencode(dict(before=before)) if before else ""),timeout=20000)
            check(r.status==200,"raw history HTTP")
            body=r.json()
            for p in body["points"]:
                t=(device,key,stamp(p["observed_at_utc"]))
                check(t not in raw,"raw duplicates")
                raw[t]=(number(p["value_decimal"]),p["quality"])
            if not body.get("truncated"):break
            nxt=body["next_before"]
            check(nxt and (before is None or stamp(nxt)<stamp(before)),"raw pagination")
            before=nxt
        r=page.context.request.get(path+"&resolution=auto",timeout=20000)
        check(r.status==200,"chart history HTTP")
        body=r.json()
        for p in body["points"]:
            plotted[(device,key,stamp(p["observed_at_utc"]))]=(number(p["value_decimal"]),p["quality"])
    check(len(raw)>500 and len(plotted)>0,"real historical coverage")
    with page.expect_download(timeout=30000) as d:
        work.get_by_role("button",name="CSV точок графіка",exact=True).click()
    graph=read_csv(d.value)
    found={(r["device_key"],r["signal_key"],stamp(r["observed_at_utc"])):(number(r["value_decimal"]),r["quality"]) for r in graph}
    check(len(graph)==len(found) and found==plotted,"graph CSV exact parity")
    with page.expect_download(timeout=90000) as d:
        work.get_by_role("button",name="Інженерний CSV",exact=True).click()
    exported=read_csv(d.value)
    check(bool(exported),"engineering CSV empty")
    end=exported[-1]
    check(end["record_type"]=="export_end" and end["export_state"]=="complete","engineering completeness")
    check(int(end["expected_records"])==int(end["written_records"])==len(exported)-1==len(raw),"engineering counts")
    found={}
    evidence=0
    for r in exported[:-1]:
        check(r["record_type"]=="sample","sample row")
        t=(r["device_key"],r["signal_key"],stamp(r["observed_at_utc"]))
        check(t not in found,"engineering duplicate")
        found[t]=(number(r["value_decimal"]),r["quality"])
        if r["archive_evidence_state"]=="recorded":
            proof=json.loads(r["archive_reference"])
            check(all(proof.get(k) for k in ("field_id","frame_id","poll_id","mapping_revision")),"retained reference")
            evidence+=1
        else:
            check(r["archive_evidence_state"] in ("missing_or_mismatched","legacy_or_other"),"evidence state")
            check(not r["archive_reference"],"unexpected reference")
    check(found==raw and evidence>0,"raw/evidence parity")
    emit("ARCHIVE_EXPORT",raw_records=len(raw),graph_points=len(graph),engineering_records=len(found),
         evidence_references=evidence,source_count=len(SERIES),range=[START,API_END],physical_verified=False)

if __name__=="__main__":
    main(accept)
    print("V166_ARCHIVE_EXPORT_LIVE=PASS G7=OPEN")
