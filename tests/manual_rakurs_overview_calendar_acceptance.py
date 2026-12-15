"""Live Overview calendar acceptance, without changing UI or archive."""
from decimal import Decimal as D
from time import monotonic
from urllib.parse import parse_qs,urlsplit
from manual_rakurs_v173_derived import BASE,main,emit

DAY="2026-12-14"
PROFILE="/api/v1/energy/profile"
ROLLUP="/api/v1/parallel/site-rollup"
BOUNDARY="/api/v1/energy/hour-boundaries"

def matches(response,path,period,day):
    u=urlsplit(response.url)
    q=parse_qs(u.query)
    return u.path==path and q.get("period")==[period] and q.get("date")==[day] and (path!=PROFILE or q.get("method")==["branch-calendar-v1"])

def number(text):
    return D("".join(text.replace("−","-").replace("кВт·год","").split()).replace(",","."))

def accept(page,_):
    page.goto(BASE+"/#/overview")
    root=page.locator(".rakurs-energy-section")
    root.wait_for(timeout=30000)
    root.scroll_into_view_if_needed()
    date=root.locator(".product-analytics-controls input[type=date]")
    period=root.locator(".product-analytics-controls select")
    failures=[]
    closed=None
    for mode,n in (("day",24),("month",31),("year",12)):
        try:
            start=monotonic()
            with page.expect_response(lambda r:matches(r,PROFILE,mode,DAY),timeout=30000) as p, page.expect_response(lambda r:matches(r,ROLLUP,mode,DAY),timeout=30000) as q:
                if mode=="day":
                    date.fill(DAY)
                    date.dispatch_event("change")
                else:
                    period.select_option(mode)
            assert p.value.status==q.value.status==200, f"HTTP V1={p.value.status} V2={q.value.status}"
            profile=p.value.json()
            rollup=q.value.json()
            assert profile["counter_scope"]=="branch_gross_sum" and profile["physical_scope_verified"] is False, "V1 source scope"
            assert profile["date"]==DAY and profile["period"]==mode and len(profile["buckets"])==n, "V1 calendar selection/bucket count"
            assert profile["state"] not in ("unavailable","sample_limit"), "V1 unavailable"
            assert profile["summary"]["matched_intervals"]>0, "V1 no matched intervals"
            if mode=="day":
                closed=profile["summary"]["channels"]
                assert profile["summary"]["matched_intervals"]==24, f"Closed day V1 coverage: {profile[\"summary\"][\"matched_intervals\"]}/24"
            elif mode=="month":
                selected=next(b for b in profile["buckets"] if b["local_key"]==DAY)
                assert selected["common"]["matched_hours"]==24, "Month V1 closed-day coverage: %s/24"%selected["common"]["matched_hours"]
                assert closed is not None and all(D(str(selected["common"]["channels"][k]))==D(str(v)) for k,v in closed.items()), "V1 day/month channel parity"
            cache=profile.get("report_cache",{})
            if mode!="day":
                assert all("2026-12-%02d"%i in cache["materialized_days"] for i in range(4,15)), "Missing materialized V1 days"
            assert rollup["cache"]=="persisted_v2" and rollup["period"]==mode and rollup["date"]==DAY, "V2 selection/source"
            scenario=rollup["scenarios"]["native_branch_sum"]
            assert D(str(scenario["covered_seconds"]))>0, "V2 no coverage"
            assert scenario["totals"] is not None, "V2 no totals"
            box=root.locator(".overview-site-balance")
            box.locator(".overview-v2-total").first.wait_for(timeout=30000)
            box.locator(".overview-v2-residual strong").first.wait_for(timeout=30000)
            root.locator(".rakurs-energy-coverage").wait_for(timeout=30000)
            totals=box.locator(".overview-v2-total").all_text_contents()
            assert len(totals)==2, "V2 DOM total count"
            for label,key in zip(totals,("incoming_kwh","outgoing_kwh")):
                assert abs(number(label)-D(str(scenario[key])))<=D(".000501"), "V2 DOM "+key
            residual=box.locator(".overview-v2-residual strong").first.inner_text()
            assert abs(number(residual)-D(str(scenario["residual_kwh"])))<=D(".000501"), "V2 DOM residual"
            emit("OVERVIEW_CALENDAR_RESULT",period=mode,result="PASS",seconds=round(monotonic()-start,3),
                 v1_hours=profile["summary"]["matched_intervals"],v2_covered_seconds=scenario["covered_seconds"],
                 v2_incoming=scenario["incoming_kwh"],v2_outgoing=scenario["outgoing_kwh"],
                 materialized_days=len(cache.get("materialized_days",[])))
        except Exception as exc:
            failures.append(mode)
            emit("OVERVIEW_CALENDAR_RESULT",period=mode,result="FAIL",error=type(exc).__name__,detail=str(exc)[:250])
    try:
        period.select_option("day")
        date.fill("2026-12-15")
        date.dispatch_event("change")
        diagnostic=root.locator(".overview-hour-boundaries")
        diagnostic.locator("summary").click()
        with page.expect_response(lambda r:matches(r,BOUNDARY,"day","2026-12-15"),timeout=30000) as p:
            diagnostic.get_by_role("button",name="Перевірити записи",exact=True).click()
        data=p.value.json()
        assert p.value.status==200 and data["method"]=="hour_boundary_counter_ledger_v1", "Boundary HTTP/source"
        assert len(data["streams"])==14, "Boundary streams"
        diagnostic.locator(".overview-hour-common").wait_for(timeout=20000)
        assert diagnostic.locator("tbody tr").count()==7, "Boundary DOM rows"
        summary=data["common_balance"]["summary"]
        emit("OVERVIEW_HOUR_BOUNDARY_RESULT",result="PASS",accepted=len(data["accepted_boundaries"]),supported_hours=summary["supported_hours"])
    except Exception as exc:
        failures.append("hour-boundaries")
        emit("OVERVIEW_HOUR_BOUNDARY_RESULT",result="FAIL",error=type(exc).__name__,detail=str(exc)[:250])
    emit("OVERVIEW_CALENDAR_ACCEPTANCE",result="FAIL" if failures else "PASS",failures=failures)
    if failures:raise SystemExit(2)

if __name__=="__main__":main(accept)
