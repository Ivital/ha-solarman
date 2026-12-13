"""Compare the retained 12 December power export with both verified voltage archives."""
from collections import Counter
import csv
from hashlib import sha256
from pathlib import Path
import struct
import sys
from time import perf_counter
from urllib.parse import parse_qs, urlsplit

from manual_rakurs_v166_battery_stats import DAY, DIGEST
from manual_rakurs_v173_derived import BASE, check, emit, main, num


def wire(rows):
    hashes = {i:sha256() for i in (1,2)}
    counts = {i:Counter() for i in (1,2)}
    for row in rows:
        slot = int(row["slot"])
        if not row["poll_uid"]:
            counts[slot]["unknown"] += 1
            continue
        buf = bytes.fromhex(row["response_hex"])
        check(len(buf) in (255,259), "frame size")
        words = struct.unpack_from(">125H",buf,3 if len(buf)==255 else 9)
        values = [words[i-584] for i in (598,599,600,609)]
        hashes[slot].update((",".join([row["frame_id"],*map(str,values)])+"\n").encode("ascii"))
        counts[slot][row["voltage_state"]] += 1
    return {slot:(hashes[slot].hexdigest(),dict(counts[slot])) for slot in (1,2)}


def observe(page, slot, day, action):
    def selected(r):
        url = urlsplit(r.url)
        params = parse_qs(url.query)
        return (url.path=="/api/v1/grid/day" and params.get("day")==[day] and
                params.get("method")==["verified-v1"] and params.get("slot")==[str(slot)])
    started = perf_counter()
    with page.expect_response(selected) as result:
        action()
    response = result.value
    data = response.json()
    check(response.status==200 and data["state"]=="available" and data["complete_day"] and
          data["slot_no"]==slot and data["day"]==day and data["scope"]=="grid_wide_frame_v1" and
          data["physical_verified"] is False, "archive "+str(slot)+" "+str(data.get("state")))
    grid = page.locator(".grid-day")
    source = grid.locator(f'.grid-day-source[data-slot="{slot}"][data-day="{day}"]')
    source.wait_for()
    check(str(data["observed"]) in source.inner_text() and
          sum(data["voltage_counts"].values())==data["observed"], "observation counts")
    peak = data["frames"][data["peak"]]
    grid.get_by_role("button",name="Найбільша різниця між фазами").click()
    inspection = grid.locator(".grid-inspect")
    check(inspection.get_attribute("data-frame")==str(peak["frame_id"]) and
          inspection.get_attribute("data-state")==peak["voltage_state"], "peak identity")
    shown = grid.locator(".grid-voltage strong").all_inner_texts()
    check([num(v.replace(" В","").replace(",",".")) for v in shown]==[num(v) for v in peak["v"][:3]], "peak volts")
    check(grid.locator(".grid-gap").count()==len(data["gaps"]), "gaps")
    emit("GRID_ARCHIVE",slot=slot,day=day,ready_ms=round((perf_counter()-started)*1000),
         observed=data["observed"],rejected=data["rejected"],states=data["voltage_counts"],
         zeros=data["zero_triplets"],peak=peak["frame_id"],gaps=len(data["gaps"]))
    return data


def accept(page, responses):
    page.goto(BASE+"/#/grid")
    grid = page.locator(".grid-day")
    date = grid.get_by_label("Доба за Києвом",exact=True)
    source = grid.get_by_label("Джерело фазної напруги",exact=True)
    date.wait_for()
    check(source.input_value()=="1","default master")
    # Wait for the initial request to finish, even if the current day is unavailable.
    page.wait_for_function("""()=>{const node=document.querySelector('.grid-day-body');
        return !!node?.textContent && !node.textContent.includes('Читання архіву');}""")
    def select_day():
        if date.input_value()==DAY:
            date.dispatch_event("change")
        else:
            date.fill(DAY)
    for slot,action in ((1,select_day),(2,lambda:source.select_option("2"))):
        d = observe(page,slot,DAY,action)
        digest, counts = reference[slot]
        check(d["voltage_digest"]==digest and d["voltage_counts"]==counts,"raw U/Hz mismatch "+str(slot))
        check(d["rejected"]==counts["unknown"],"rejected frames")
        emit("GRID_WIRE",slot=slot,matched=d["observed"]-d["rejected"],fields=4)
    indicator = page.locator(".grid-live-window")
    check("Поточна мережа" in indicator.inner_text(), "separate present observation")
    emit("GRID_LIVE",master=indicator.get_attribute("data-state"),archive_slot=2,physical_verified=False)


if __name__ == "__main__":
    payload = Path(sys.argv[1]).read_bytes()
    check(sha256(payload).hexdigest()==DIGEST, "different #196 export")
    reference = wire(csv.DictReader(payload.decode("utf-8-sig").splitlines()))
    main(accept)
