"""One authenticated acceptance of the remaining archive block; no repeat CSV export."""
from datetime import datetime,timedelta
from urllib.parse import urlencode,urlsplit
from manual_rakurs_v173_derived import BASE,check,emit,main
START="2026-12-11T10:00:00.000Z"
END="2026-12-11T12:00:00.000Z"
DEVICE="deye_inverter_1"
KEY="pv_power"

def accept(page,_):
    responses=[]
    page.on("response",lambda r:responses.append(r) if urlsplit(r.url).path=="/api/v1/parallel/site-history" and r.status==200 else None)
    link=urlencode({"mode":"system","scope":"native_branch_sum","a":START,"b":END,"s":DEVICE+"/"+KEY})
    page.goto(BASE+"/#/archive?"+link)
    wb=page.locator(".archive-workbench")
    wb.locator(".period-reading").wait_for(timeout=60000)
    check(wb.locator(".archive-inspect-values strong").count()==5,"five V2 channels")
    check(wb.get_by_role("button",name="Інженерний CSV",exact=True).count()==0,"no derived raw export")
    check(bool(responses),"V2 response")
    buckets=[]
    for response in responses:
        data=response.json()
        check(data["method"]=="site_common_utc5_barrier_v2","method")
        check(data["aggregation_verified"] is False,"physical claim")
        buckets.extend(data["scenarios"]["native_branch_sum"]["buckets"])
    check(bool(buckets),"V2 buckets")
    full=sum(b["state"]=="full" for b in buckets)
    covered=sum(float(b["covered_seconds"]) for b in buckets)
    expected=sum(float(b["expected_seconds"]) for b in buckets)
    check(expected>0 and 0<=covered<=expected,"coverage bounds")
    check(str(full)+" повних / "+str(len(buckets))+" інтервалів" in wb.inner_text(),"coverage DOM")
    emit("SYSTEM_ARCHIVE",scope="native_branch_sum",buckets=len(buckets),full=full,covered_seconds=covered,expected_seconds=expected,physical_verified=False)
    wb.get_by_role("button",name="Локальні записи",exact=True).click()
    wb.get_by_role("button",name="Системні інтервали",exact=True).wait_for()
    wb.locator(".period-reading").wait_for()
    wb.get_by_text("Покриття первинних записів",exact=True).click()
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/archive/series-coverage",timeout=30000) as result:
        wb.get_by_role("button",name="Перевірити первинні прогалини",exact=True).click()
    check(result.value.status==200,"coverage HTTP")
    report=result.value.json()
    check(report["state"]=="available" and report["method"]=="stored_timestamp_gaps_v1","coverage method")
    check(report["physical_verified"] is False and report["expected_poll_count"] is None,"coverage physical claim")
    wb.get_by_text("Записів: "+str(report["record_count"])+" · числових: "+str(report["finite_count"]),exact=True).wait_for()
    # One independent bounded raw query, no repeated export or cross-page audit.
    r=page.context.request.get(BASE+"/api/v1/history/range?"+urlencode({"device":DEVICE,"key":KEY,"start":START,"end":"2026-12-11T12:00:00.000999Z"}),timeout=20000)
    check(r.status==200,"primary history HTTP")
    raw=r.json()
    check(not raw["truncated"] and len(raw["points"])==report["record_count"],"raw count")
    ts=[datetime.fromisoformat(p["observed_at_utc"].replace("Z","+00:00")) for p in raw["points"]]
    gaps=[(b-a)//timedelta(microseconds=1) for a,b in zip(ts,ts[1:])]
    check(sum(g>120000000 for g in gaps)==report["interior_gap_count"],"exact gap count")
    emit("LOCAL_ARCHIVE_COVERAGE",records=report["record_count"],finite=report["finite_count"],gaps=report["interior_gap_count"],threshold=report["gap_threshold_seconds"],physical_verified=False)

if __name__=="__main__":
    main(accept)
    print("V166_ARCHIVE_INTEGRATED_LIVE=PASS G7=OPEN")
