"""Read-only live CAMS CSV acceptance. NASA already passed on 5ba2d5c0."""
import csv
from datetime import datetime
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from manual_rakurs_v173_derived import BASE, check, emit, main

SOLAR = ("ghi_wh_m2", "clear_wh_m2")
COMPONENTS = {
    "toa_wh_m2", "clear_wh_m2", "clear_bhi_wh_m2",
    "clear_dhi_wh_m2", "clear_bni_wh_m2", "ghi_wh_m2",
    "bhi_wh_m2", "dhi_wh_m2", "bni_wh_m2",
}
SOURCES = (
    ("nasa", "NASA POWER"), ("cams", "CAMS"),
    ("selected", "NASA+CAMS (NASA priority)"),
)


def equal(actual, expected):
    if expected is None:
        return actual == ""
    return actual != "" and Decimal(actual) == Decimal(str(expected))


def verify(page, period, day):
    box = page.locator(".product-cams-history")
    if box.evaluate("(e) => e.open"):
        box.locator("summary").first.click()
    box.locator("select").first.evaluate("(e,v) => {e.value=v}", period)
    box.locator("input[type=date]").first.evaluate("(e,v) => {e.value=v}", day)

    def matches(response):
        url = urlsplit(response.url)
        q = parse_qs(url.query)
        return (url.path == "/api/v1/weather/solar" and
                q.get("period") == [period] and q.get("date") == [day])

    with page.expect_response(matches, timeout=60000) as captured:
        box.locator("summary").first.click()
    response = captured.value
    check(response.status == 200, "CAMS HTTP")
    data = response.json()
    check(data["state"] == "available", "CAMS archive unavailable")
    export = box.get_by_role("button", name="Експорт CSV", exact=True)
    export.wait_for()
    with page.expect_download(timeout=30000) as downloaded:
        export.click()
    with downloaded.value.path().open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    index = {(r["start_utc"], r["source"], r["field"]): r for r in rows}
    check(len(index) == len(rows), "Duplicate CAMS CSV rows")
    verified = set()
    stats = dict(zero=0, missing=0, partial=0, source_count_rows=0)

    def compare(b, source, field, unit, expected, covered, full, available):
        key = (b["start"], source, field)
        r = index[key]
        for name, value in dict(end_utc=b["end"], local_label=b["label"],
                                period=period, selected_date=day, unit=unit).items():
            check(r[name] == value, str(key) + " " + name)
        for name, value in dict(expected_hours=expected, covered_hours=covered,
                                complete_value=full, available_value=available).items():
            check(equal(r[name], value), str(key) + " " + name)
        check(key not in verified, "Repeated expected key")
        verified.add(key)
        if field.startswith("source_hours_"):
            stats["source_count_rows"] += 1
        elif full is None:
            stats["missing" if available is None else "partial"] += 1
        elif Decimal(str(full)) == 0:
            stats["zero"] += 1

    for b in data["buckets"]:
        hours = (datetime.fromisoformat(b["end"]) -
                 datetime.fromisoformat(b["start"])).total_seconds() / 3600
        for key, source in SOURCES:
            r = b[key]
            check(r["expected_hours"] == hours and 0 <= r["hours"] <= hours,
                  "CAMS interval or coverage")
            for field in SOLAR:
                compare(b, source, field, "Wh/m2", hours, r["hours"],
                        r[field], r["available_values"][field])
            if key == "cams":
                check(set(r["components"]) == COMPONENTS, "CAMS component inventory")
                full = r["hours"] == hours and hours > 0
                for field in SOLAR:
                    check(r["components"][field] == r["available_values"][field],
                          "CAMS duplicate API representation differs")
                for field in sorted(COMPONENTS.difference(SOLAR)):
                    value = r["components"][field]
                    compare(b, source, field, "Wh/m2", hours, r["hours"],
                            value if full else None, value)
                for field, unit in (("reliability_mean", "fraction"),
                                    ("reliability_below_one", "hours")):
                    value = r[field]
                    compare(b, source, field, unit, hours, r["hours"],
                            value if full else None, value if r["hours"] else None)
            if key == "selected":
                check(set(r["source_hours"]) == {"nasa", "cams"} and
                      sum(r["source_hours"].values()) == r["hours"], "Source coverage")
                for provider, count in r["source_hours"].items():
                    compare(b, source, "source_hours_" + provider, "hours",
                            hours, r["hours"], None, count)

    check(len(verified) == len(rows) == 17 * len(data["buckets"]),
          "CAMS CSV inventory")
    emit("CAMS_CSV_PASS", period=period, date=day, buckets=len(data["buckets"]),
         verified_rows=len(verified), duplicate_rows=0, **stats)


def accept(page, _responses):
    page.goto(BASE + "/#/pv")
    page.locator(".solar-tabs").get_by_role(
        "button", name="Сонячний ресурс", exact=True
    ).click()
    verify(page, "day", "2025-07-01")
    verify(page, "month", "2026-12-12")


if __name__ == "__main__":
    main(accept)
    print("RAKURS_V166_CAMS_CSV=PASS G7=OPEN")
