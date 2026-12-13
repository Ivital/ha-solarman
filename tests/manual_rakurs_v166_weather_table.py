"""One read-only live browser session: archive coverage versus calendar progress."""
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo
from manual_rakurs_v173_derived import BASE, check, emit, main


def progress(b, now):
    start = datetime.fromisoformat(b["start"]).timestamp()
    end = datetime.fromisoformat(b["end"]).timestamp()
    hours = int((end - start) / 3600)
    complete = max(0, min(hours, int((now - start) // 3600)))
    state = "future" if now < start else "ongoing" if now < end else "elapsed"
    return (state, complete, hours)


def verify(page, kind, day):
    nasa = kind == "nasa"
    box = page.locator(".product-weather-history" if nasa else ".product-cams-history")
    endpoint = "/api/v1/weather/history" if nasa else "/api/v1/weather/solar"
    box.locator("select").first.evaluate("(e)=>{e.value='month'}")
    box.locator("input[type=date]").first.evaluate("(e,v)=>{e.value=v}", day)

    def match(response):
        u = urlsplit(response.url)
        q = parse_qs(u.query)
        return u.path == endpoint and q.get("period") == ["month"] and q.get("date") == [day]

    before = page.evaluate("Date.now()/1000")
    with page.expect_response(match, timeout=60000) as captured:
        box.locator("summary").first.click()
    check(captured.value.status == 200, "weather HTTP")
    data = captured.value.json()
    check(data["state"] == "available", "archive unavailable")
    note = box.locator("[data-weather-calendar]")
    note.wait_for()
    table = box.locator(".weather-hourly")
    table.locator("summary").click()
    rows = table.locator("tbody tr")
    check(rows.count() == len(data["buckets"]), "calendar row count")
    after = page.evaluate("Date.now()/1000")
    expected = completed = 0
    states = dict(future=0, ongoing=0, elapsed=0)
    overlaps = 0
    for i, b in enumerate(data["buckets"]):
        row = rows.nth(i)
        cell = row.locator("[data-calendar-state]")
        actual = (cell.get_attribute("data-calendar-state"),
                  int(cell.get_attribute("data-completed-hours")),
                  int(cell.get_attribute("data-expected-hours")))
        check(actual in (progress(b, before), progress(b, after)),
              "calendar row " + b["start"])
        state, done, hours = actual
        expected += hours
        completed += done
        states[state] += 1
        if not nasa:
            wanted = [b["nasa"]["hours"], b["cams"]["hours"],
                      b["selected"]["source_hours"]["nasa"],
                      b["selected"]["source_hours"]["cams"]]
            shown = [int(v) for v in row.locator("[data-weather-coverage]").all_text_contents()]
            check(shown == wanted, "CAMS standalone/selected coverage")
            check(sum(shown[2:]) == b["selected"]["hours"], "selected source sum")
            if shown[1] > shown[3]:
                overlaps += 1
    check(int(note.get_attribute("data-completed-hours")) == completed, "calendar completed total")
    check(int(note.get_attribute("data-expected-hours")) == expected, "calendar expected total")
    emit("WEATHER_TABLE_PASS", kind=kind, day=day, rows=rows.count(),
         completed_hours=completed, expected_hours=expected,
         not_yet_completed_hours=expected-completed, states=states,
         cams_overlap_intervals=overlaps)


def accept(page, _responses):
    day = datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/Kyiv")).date().isoformat()
    page.goto(BASE + "/#/pv")
    tabs = page.locator(".solar-tabs")
    tabs.get_by_role("button", name="Погода", exact=True).click()
    verify(page, "nasa", day)
    tabs.get_by_role("button", name="Сонячний ресурс", exact=True).click()
    verify(page, "cams", day)


if __name__ == "__main__":
    main(accept)
    print("RAKURS_V166_WEATHER_TABLE=PASS G7=OPEN")
