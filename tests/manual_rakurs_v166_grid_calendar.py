"""One range, two grid hypotheses from the same responses, one calendar day."""
from datetime import datetime, timedelta
from decimal import Decimal as D, localcontext
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from manual_rakurs_v166_hourly import totals, TOL
from manual_rakurs_v173_controls import HISTORY, ROLLUP, SCOPES, decimal, download_rows, micros, require
from manual_rakurs_v173_derived import BASE, emit, main

DAY = "2026-12-12"
ENERGY = "/api/v1/energy"


def compare(reports, rows):
    require(reports and rows, "missing comparison data")
    cursor = micros(reports[0]["start"])
    signature = reports[0]["source_signature"]
    sums = [D(0)]*6
    seconds = excluded = D(0)
    count = matched = drift = 0
    for r in reports:
        require(r["source_signature"] == signature and r["aggregation_verified"] is False and
                r["generator_source"] == "master_only" and micros(r["start"]) == cursor, "mixed site source")
        left, right = [r["scenarios"][s]["buckets"] for s in SCOPES]
        for a, b in zip(left, right, strict=True):
            row = rows[count]
            count += 1
            start, end = micros(a["start"]), micros(a["end"])
            require(cursor == start == micros(b["start"]) == micros(row["start_utc"]) and
                    end == micros(b["end"]) == micros(row["end_utc"]) ==
                    min((start//300000000+1)*300000000, micros(r["end"])), "axis")
            cursor = end
            origin = a.get("history_origin", "raw")
            cutoff = a.get("snapshot_cutoff_utc") or r["source_cutoff_utc"]
            require(row["source_signature"] == signature and row["data_revision"] == r["data_revision"]
                    and row["method"] == r["method"] == "site_common_utc5_barrier_v2"
                    and row["aggregation_verified"] == "false"
                    and row["history_origin"] == origin == b.get("history_origin", "raw")
                    and micros(row["snapshot_cutoff_utc"]) == micros(cutoff) ==
                    micros(b.get("snapshot_cutoff_utc") or r["source_cutoff_utc"]), "provenance")
            ca, x = totals([a])
            cb, y = totals([b])
            require((decimal(row["native_seconds"]),decimal(row["ct_seconds"])) == (ca,cb), "support")
            duration = D(end-start)/1000000
            values = [x[1]-x[5] if ca else None, y[1]-y[5] if cb else None, x[10], y[10]]
            if ca == cb == duration:
                matched += 1
                seconds += duration
                values.extend([values[0]-values[1], values[2]-values[3]])
                sums = [s+v for s,v in zip(sums,values)]
                changed = any(abs(x[i]-y[i]) > TOL for i in (0,2,3,4,6,7)) or abs(values[4]-values[5]) > TOL
                drift += int(changed)
                state = "other_flows_differ" if changed else "matched"
            else:
                excluded += duration
                state = "excluded"
                values.extend([None,None])
            keys = ("native_grid_net_kwh","ct_grid_net_kwh","native_residual_kwh","ct_residual_kwh",
                    "grid_delta_kwh","residual_delta_kwh")
            require(row["state"] == state and [decimal(row[k]) for k in keys] == values, "CSV accounting")
        require(cursor == micros(r["end"]), "truncated chunk")
    require(count == len(rows) and matched, "no comparable interval or wrong row count")
    return dict(buckets=count, matched=matched, excluded_s=excluded, common_s=seconds, drift=drift,
                native_kwh=sums[0], ct_kwh=sums[1], native_residual=sums[2], ct_residual=sums[3],
                grid_delta=sums[4], residual_delta=sums[5], physical_verified=False)


def verify_grid(page, responses):
    box = page.locator(".product-counter-report .site-grid-comparison")
    box.locator("summary").wait_for(timeout=30000)
    reads = len(responses)
    box.locator("summary").click()
    rows = download_rows(page, box.get_by_role("button", name="CSV порівняння мережі", exact=True))
    require(len(responses) == reads and all(r.status == 200 for r in responses), "unexpected history request")
    reports = [r.json() for r in responses]
    with localcontext() as ctx:
        ctx.prec = 100
        result = compare([r for r in reports if r.get("scenarios")], rows)
    for key,text in zip(("native_kwh","ct_kwh","native_residual","ct_residual","grid_delta","residual_delta"),
                        box.locator("[data-grid-value] strong").all_text_contents(), strict=True):
        require(text.endswith(" кВт·год") and
                abs(D("".join(text.split()[:-1]).replace(",","."))-result[key]) <= D("0.000000501"), "DOM "+key)
    box.locator("summary").click()
    return dict(result, reads=reads, first=rows[0]["start_utc"], last=rows[-1]["end_utc"])


def accept(page, _responses):
    page.goto(BASE+"/#/trends")
    apply = page.get_by_role("button",name="Застосувати період",exact=True)
    fields = apply.locator("..").locator("input[type=datetime-local]")
    fields.nth(0).fill(DAY+"T00:00")
    fields.nth(1).fill(DAY+"T23:59")
    start = datetime.fromisoformat(DAY).replace(tzinfo=ZoneInfo("Europe/Kyiv"))
    lo, hi = (micros(t.isoformat()) for t in (start,start+timedelta(days=1)))
    captured = {path:[] for path in (HISTORY, ROLLUP, ENERGY)}
    def collect(response):
        u = urlsplit(response.url)
        q = parse_qs(u.query)
        if u.path == HISTORY:
            # A cancelled automatic range can finish while the picker changes.
            if not lo <= micros(q["start"][0]) < micros(q["end"][0]) <= hi-1000:
                return
        elif u.path not in captured or q.get("date") != [DAY]:
            return
        captured[u.path].append(response)
    page.on("response", collect)
    apply.click()
    page.locator('.product-counter-report .product-balance[data-start-utc="2026-12-11T22:00:00.000Z"]').wait_for(timeout=30000)
    result = verify_grid(page,captured[HISTORY])
    require(micros(result["first"]) == lo and micros(result["last"]) == hi-1000, "range picker")
    emit("GRID_COMMON", **result)
    page.get_by_label("Період енергетичного звіту").select_option("day")
    panel = page.locator(".product-counter-report")
    panel.get_by_text("Період за датою "+DAY, exact=False).nth(1).wait_for(timeout=25000)
    panel.locator(".product-balance > .product-phase-row").first.wait_for(timeout=25000)
    require(len(captured[ROLLUP]) == 1 and len(captured[ENERGY]) == 2, "calendar reads")
    rollup = captured[ROLLUP][0].json()
    require(rollup["period"] == "day" and rollup["date"] == DAY and micros(rollup["first"]) == lo
            and micros(rollup["last"]) == hi and rollup["cache"] == "persisted_v2", "rollup date")
    devices = set()
    for r in captured[ENERGY]:
        data = r.json()
        devices.add(parse_qs(urlsplit(r.url).query)["device"][0])
        require(data["period"] == "day" and data["date"] == DAY and micros(data["start"]) == lo
                and micros(data["period_end"]) == hi and micros(data["anchor"]) == hi-1
                and data["aggregate_verified"] is False and data["counters"], "counter calendar")
        for c in data["counters"]:
            require(lo <= micros(c["first_at"]) <= micros(c["last_at"]) < hi, "counter outside day")
    require(len(devices) == 2 and len(captured[HISTORY]) == result["reads"], "unexpected reads")
    emit("CALENDAR_DAY", day=DAY, devices=len(devices), first=rollup["first"], end_exclusive=rollup["last"])
    require(not result["drift"], "non-grid discrepancies require review")


if __name__ == "__main__":
    main(accept)
