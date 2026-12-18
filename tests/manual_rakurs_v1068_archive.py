"""Run from the browser venv against the deployed release with an admin login."""
import hashlib
import re
from pathlib import Path

from manual_rakurs_v173_derived import BASE, check, emit, main


def accept(page, _):
    page.set_default_timeout(60000)
    url = BASE + "/#/archive?a=2026-12-14T21:45:00Z&b=2026-12-14T21:48:00Z&s=deye_inverter_1/battery_power"
    toggle = page.get_by_label("Показати умовні вимірювання V1066", exact=True)

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    plot = page.locator(".archive-plots")
    details = page.locator(".archive-coverage-details")

    def snapshot():
        page.locator(".archive-inspect table").wait_for()
        if not details.evaluate("e=>e.open"):
            details.locator("summary").click()
        button("Перевірити первинні прогалини").click()
        stats = details.locator(".archive-series-summary")
        stats.wait_for()
        check("Записів: 13 · числових: 13" in stats.inner_text(), "diagnostics unavailable or changed")
        summary = page.locator(".archive-series-summary").all_inner_texts()
        check(len(summary) >= 2 and "13 отриманих записів" in summary[0], "coverage")
        check(not re.search(r"\.\d{6}\.\d{6}", page.locator("body").inner_text()), "duplicate fraction")
        table = page.locator(".archive-inspect table").inner_text()
        exports = {}
        for name in ("CSV точок графіка", "Експорт CSV"):
            with page.expect_download() as download:
                button(name).click()
            data = Path(download.value.path()).read_bytes()
            check(len(data.splitlines()) > 1 and b"conditional_unapproved" not in data, name)
            for stamp in ("27.717512", "37.758466", "48.741095", "59.439631"):
                check(("46:" + stamp).encode() not in data, "conditional timestamp in " + name)
            exports[name] = hashlib.sha256(data).hexdigest()
        emit("ARCHIVE", enabled=toggle.is_checked(), sha256=exports)
        return summary, table, exports

    page.goto(url)
    toggle.wait_for()
    check(not toggle.is_checked(), "default")
    before = snapshot()
    with page.expect_response(lambda r: r.url.endswith("/jsonl-intake/bfafc001ea655db79d851b8cac8975e7153289255e2a4ccccd2f3c480dac1314/reconcile")) as response:
        toggle.check()
    report = response.value.json()
    check(report["rows"] == len(report["candidates"]) == 68 and report["signals"] == 64
          and report["frames"] == 4 and report["database_writes"] == 0
          and report["import_available"] is False and report["aggregate_eligible"] is False, "packet")
    plot.get_by_text("Умовні значення (4)", exact=True).click()
    rows = plot.locator("details li").all_inner_texts()
    expected = [(1271477, "27.717512", "1,082"), (1271506, "37.758466", "1,277"),
                (1271534, "48.741095", "1,249"), (1271538, "59.439631", "1,075")]
    check(len(rows) == 4, "point count")
    for row, (frame, stamp, value) in zip(rows, expected):
        check("23:46:" + stamp in row and str(frame) in row and value + " кВт" in row, row)
    plot.scroll_into_view_if_needed()
    plot.locator("canvas").first.wait_for()
    page.wait_for_function("""() => Array.from(document.querySelectorAll('.archive-plots *'))
        .some(el=>el.__rakursProductEntry?.chart?.getOption().series.some(s=>
        s.id==='conditional-v1066' && s.symbol==='diamond' && s.data.length===4))""")
    check(before == snapshot(), "CSV, table or coverage changed")
    toggle.uncheck()
    page.locator(".archive-inspect table").wait_for()
    check(plot.locator("details li").count() == 0, "points after toggle off")
    page.goto(url.replace("inverter_1", "inverter_2"))
    page.get_by_text("Джерело: Deye №2", exact=True).wait_for()
    toggle.check()
    page.get_by_text("Пакет V1066 стосується лише Deye №1.", exact=True).wait_for()
    check(plot.locator("details li").count() == 0, "slot 2")
    button("Системні інтервали").click()
    page.get_by_text(re.compile("^Системний архів V2")).first.wait_for()
    check(toggle.count() == 0 and plot.locator("details li").count() == 0, "system")


if __name__ == "__main__":
    main(accept)
    print("V1068_ARCHIVE_LIVE=PASS")
