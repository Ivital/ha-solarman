"""One authenticated GET of the incident day, a local CSV and one exact archive lookup."""
from collections import Counter
import csv
from time import perf_counter
from urllib.parse import parse_qs, urlsplit

from manual_rakurs_v173_derived import BASE, check, emit, main


def exercise(page, day):
    journal = page.locator(".channel-journal")
    journal.locator("summary").click()
    journal.locator('input[type=date]').fill(day)
    start = perf_counter()
    with page.expect_response(lambda r:urlsplit(r.url).path == "/api/v1/alerts/channels") as response:
        journal.get_by_role("button", name="Завантажити", exact=True).click()
    r = response.value
    data = r.json()
    check(r.status == 200 and parse_qs(urlsplit(r.url).query)["day"] == [day] and
          data["data_source"] == "mysql" and data["day"] == day and data["state"] == "available"
          and data["scope"] == "wide_power_poll_metadata_v1" and data["complete_day"], "channel day")
    journal.locator(".channel-incident").first.wait_for()
    ms = round(1000*(perf_counter()-start))
    by_slot = {s["slot"]:s for s in data["slots"]}
    check(set(by_slot)=={1,2}, "slots")
    for slot, summary in by_slot.items():
        text = journal.locator(f'.channel-total[data-slot="{slot}"]').inner_text()
        check(f'{summary["accepted"]} із {summary["observed"]}' in text, "slot DOM")
        runs = [x for x in data["incidents"] if x["slot"] == slot]
        reasons = Counter()
        for item in runs:
            reasons.update(item["reasons"])
            check((item["next_success"] is not None) == (item["state"]=="success_observed"),
                  "unknown recovery")
        check(len(runs) == summary["runs"] and reasons == summary["codes"] and
              sum(reasons.values()) == summary["rejected"] == summary["observed"]-summary["accepted"],
              "incident accounting")
    with page.expect_download() as dl:
        journal.get_by_role("button",name="Експорт CSV").click()
    with dl.value.path().open(encoding="utf-8-sig",newline="") as handle:
        rows = list(csv.DictReader(handle))
    check(len(rows)==len(data["incidents"]), "CSV row count")
    for row,item in zip(rows,data["incidents"]):
        check(row["first_uid"] == item["first_uid"] and row["start_utc"] == item["start"]
              and row["next_success_utc"] == (item["next_success"] or "")
              and int(row["attempts"]) == item["attempts"] and int(row["slot"]) == item["slot"]
              and int(row["poll_id"]) == item["first_poll_id"], "CSV provenance")
    device = journal.get_by_label("Канал опитування")
    device.select_option("1")
    check(journal.locator(".channel-total").count() == 1 and
          all("Deye №1" in t for t in journal.locator(".channel-incident").all_text_contents()),"slot filter")
    device.select_option("")
    state = journal.get_by_label("Стан серії збоїв")
    state.select_option("unconfirmed")
    pending = sum(x["state"]=="unconfirmed" for x in data["incidents"])
    check(journal.locator(".channel-incident").count() == min(pending,12),"status filter")
    state.select_option("")
    first = data["incidents"][0]
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/archive/gaps") as proof:
        journal.get_by_role("button",name="Перший запит").first.click()
    check(proof.value.status == 200, "archive HTTP")
    journal.locator(f'small[data-poll="{first["first_poll_id"]}"]').wait_for()
    emit("CHANNEL_BROWSER", day=day, ready_ms=ms, slots=data["slots"], pair=data["pair"],
         csv_rows=len(rows), unconfirmed=pending, matched_poll=first["first_poll_id"])
    return by_slot, data["pair"]


def accept(page, responses):
    page.goto(BASE+"/#/events")
    slots, pair = exercise(page,"2026-12-12")
    expected = {1:(8017,7976,{"TCP_RECEIVE_TIMEOUT":38,"TCP_CONNECT_TIMEOUT":3}),
                2:(7975,7960,{"TCP_RECEIVE_TIMEOUT":15})}
    for slot,s in slots.items():
        check((s["observed"],s["accepted"],s["codes"])==expected[slot] and s["gaps_gt_45s"]==4,
              "metadata differs from #196/#197")
    check([pair[k] for k in ("common","only_1","only_2","late","reversed","max_abs_s")]
          == [7960,16,0,37,0,5.886281],"pair timing differs from #197")


if __name__=="__main__":
    main(accept)
