"""Check the rendered V2 ledger against the exact browser responses, without replay."""
from collections import defaultdict
from decimal import Decimal as D, localcontext
from time import monotonic
from urllib.parse import urlsplit

from manual_rakurs_v173_controls import HISTORY, SCOPES, decimal, download_rows, micros, require
from manual_rakurs_v173_derived import BASE, emit, main

FLOWS = (("pv", "positive"), ("grid", "positive"), ("battery", "positive"),
         ("generator", "positive"), ("load", "positive"), ("grid", "negative"),
         ("battery", "negative"), ("generator", "negative"))
KEYS = [f"{ch}_{direction}_kwh" for ch, direction in FLOWS] + [
    "incoming_kwh", "outgoing_kwh", "residual_kwh"]
HOUR = 3_600_000_000
TOL = D("1e-9")


def totals(buckets):
    values = [D(0)] * len(KEYS)
    covered = D(0)
    for b in buckets:
        seconds = decimal(b["covered_seconds"])
        require(0 <= seconds <= decimal(b["expected_seconds"]), "coverage")
        raw = [b["channels"][ch][direction+"_kwh"] for ch, direction in FLOWS]
        raw.extend(b[k] for k in KEYS[-3:])
        if not seconds:
            require(all(x is None for x in raw), "energy in gap")
            continue
        covered += seconds
        part = list(map(decimal, raw))
        require(min(part[:10]) >= 0 and abs(sum(part[:4])-part[8]) <= TOL
                and abs(sum(part[4:8])-part[9]) <= TOL
                and abs(part[8]-part[9]-part[10]) <= TOL, "balance identity")
        values = [a+b for a, b in zip(values, part)]
    return covered, values if covered else [None]*len(KEYS)


def parity(reports, scope, rows):
    require(reports and scope in SCOPES, "no V2 history")
    cursor = micros(reports[0]["start"])
    signature = reports[0]["source_signature"]
    groups = defaultdict(list)
    for r in reports:
        require(r["method"] == "site_common_utc5_barrier_v2" and r["source_signature"] == signature
                and r["generator_source"] == "master_only" and r["aggregation_verified"] is False
                and micros(r["start"]) == cursor and r["scenarios"][scope]["grid_source"] == scope,
                "wrong V2 source or repeated read")
        for b in r["scenarios"][scope]["buckets"]:
            start, end = micros(b["start"]), micros(b["end"])
            require(cursor == start < end == min((start//300000000+1)*300000000, micros(r["end"]))
                    and decimal(b["expected_seconds"]) == D(end-start)/1000000, "broken axis")
            groups[start//HOUR].append(b)
            cursor = end
        require(cursor == micros(r["end"]), "truncated response")
    require(0 < len(groups) == len(rows), "hour count")
    expected = []
    for group, row in zip(groups.values(), rows):
        a, b = micros(group[0]["start"]), micros(group[-1]["end"])
        duration = D(b-a)/1000000
        covered, values = totals(group)
        state = "missing" if not covered else "full" if covered == duration else "partial"
        require((row["method"], row["source_signature"], row["grid_scope"], row["generator_scope"],
                 row["aggregation_verified"]) == (reports[0]["method"], signature, scope, "master_only", "false"),
                "CSV scope")
        require((micros(row["start_utc"]), micros(row["end_utc"]), decimal(row["covered_seconds"]),
                 decimal(row["expected_seconds"]), row["state"]) == (a, b, covered, duration, state),
                "CSV time or coverage")
        require([decimal(row[k]) for k in KEYS] == values, "CSV kWh")
        expected.append(values)
    return expected, totals([b for group in groups.values() for b in group])


def screen(box, values):
    entries = box.locator(":scope > .product-phase-row strong").all_text_contents()
    require(len(entries) == len(values), "rendered flow count")
    for text, value in zip(entries, values):
        if value is None:
            require(text.strip() == "—", "rendered missing")
        else:
            require(text.endswith(" кВт·год") and
                    abs(D("".join(text.split()[0:-1]).replace(",", "."))-value) <= D("0.000500001"),
                    "rendered kWh")


def verify_hourly(page, responses, scope):
    section = page.locator(".hourly-balance")
    button = section.locator(f'button[data-grid-scope="{scope}"]')
    button.wait_for(timeout=30000)
    summary = page.locator(f'.product-counter-report .product-balance[data-grid-scope="{scope}"]')
    summary.locator(".product-phase-row").first.wait_for(timeout=25000)
    reads = len(responses)
    rows = download_rows(page, button)
    require(all(r.status == 200 and r.request.method == "GET" for r in responses), "history HTTP")
    reports = [r.json() for r in responses]
    with localcontext() as ctx:
        ctx.prec = 100
        expected, (covered, values) = parity([r for r in reports if r.get("scenarios")], scope, rows)
    info = section.locator(".balance-info")
    screen(info, values)
    screen(summary, values)
    hours = section.locator(".balance-hour")
    require(hours.count() == len(rows), "bar count")
    for i in sorted({0, len(rows)//2, len(rows)-1}):
        hours.nth(i).click()
        require(hours.nth(i).get_attribute("aria-pressed") == "true"
                and info.get_attribute("data-coverage-state") == rows[i]["state"], "hour selection")
        screen(info, expected[i])
    info.get_by_role("button", name="За вибраний період", exact=True).click()
    screen(info, values)
    require(len(responses) == reads, "unexpected history refetch")
    return dict(scope=scope, hours=len(rows), covered_s=covered, reads=reads,
                partial=sum(r["state"] == "partial" for r in rows),
                missing=sum(r["state"] == "missing" for r in rows), gen_in=values[3],
                gen_reverse=values[7], residual_kwh=values[10], physical_verified=False)


def accept(page, _responses):
    page.goto(BASE+"/#/trends")
    source = page.get_by_label("Джерело історії потужності")
    source.wait_for()
    day = page.locator(".full-trends .range-control").get_by_role("button", name="24 год", exact=True)
    if day.get_attribute("aria-pressed") != "true":
        day.click()
    # Finish the initial legacy scope before capturing the selected range.
    page.locator(".product-counter-report .product-balance .product-phase-row").first.wait_for(timeout=30000)
    for scope in SCOPES:
        captured = []
        def collect(response):
            if urlsplit(response.url).path == HISTORY:
                captured.append(response)
        page.on("response", collect)
        start = monotonic()
        try:
            source.select_option(scope)
            result = verify_hourly(page, captured, scope)
            require(result["covered_s"] > 0, "no covered hours")
            emit("HOURLY_V2", elapsed_ms=round((monotonic()-start)*1000), **result)
        finally:
            page.remove_listener("response", collect)


if __name__ == "__main__":
    main(accept)
