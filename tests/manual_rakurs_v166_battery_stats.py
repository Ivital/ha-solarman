"""Read the local #196 export, then compare one authenticated paired day to the wire."""
import csv
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import struct
import sys
from time import perf_counter
from urllib.parse import parse_qs, urlsplit

from manual_rakurs_v173_derived import BASE, check, emit, main, num

DIGEST = "371a206d078381bbc8ad4da6279cf1c433875e0796d66de79ef53caac1b890ef"
DAY = "2026-12-12"


def from_wire(rows):
    branches = {1:{},2:{}}
    for row in rows:
        if not row["poll_uid"]:
            continue
        slot = int(row["slot"])
        key = row["poll_uid"][:-3]
        check(row["poll_uid"].endswith(f"_0{slot}") and key not in branches[slot], "wire identity")
        buf = bytes.fromhex(row["response_hex"])
        check(len(buf) in (255,259), "wire size")
        words = struct.unpack_from(">125h",buf,3 if len(buf)==255 else 9)
        branches[slot][key] = (datetime.fromisoformat(row["captured_utc"]),words[6],
                               Decimal(words[7]+words[10])/100,int(row["frame_id"]))
    valid = {}
    for key in branches[1].keys() & branches[2].keys():
        (t,w1,a1,f1),(u,w2,a2,f2) = branches[1][key],branches[2][key]
        if 0 <= (u-t).total_seconds() <= 2:
            valid[key] = dict(w1=w1,w2=w2,a1=a1,a2=a2,net_w=w1+w2,net_a=a1+a2,frames=[f1,f2])
    return valid


def verify(data, valid):
    check(data["pairs"] == len(valid), "wire and evidence counts differ")
    check(data["opposing"]==sum(v["w1"]*v["w2"]<0 for v in valid.values()), "opposite signs")
    peak = data["peak"]
    row = valid[peak["batch_id"]]
    check(peak["frames"]==row["frames"] and num(peak["net_w"])==row["net_w"]
          and abs(row["net_w"])==max(abs(v["net_w"]) for v in valid.values()), "peak frame")
    for name in ("w1","w2","net_w","a1","a2","net_a"):
        values = [num(v[name]) for v in valid.values()]
        r = data["stats"][name]
        check((r["n"],r["zeros"],num(r["low"]),num(r["mean"]),num(r["high"])) ==
              (len(values),values.count(0),min(values),sum(values)/len(values),max(values)), name+" wire mismatch")


def exercise(page, day):
    box = page.locator(".battery-paired-day")
    box.locator("summary").click()
    field = box.locator("input[type=date]")
    field.fill(day)
    start = perf_counter()
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/battery/paired-day") as response:
        box.get_by_role("button",name="Звірити виміри").click()
    r = response.value
    d = r.json()
    check(r.status==200 and parse_qs(urlsplit(r.url).query)["day"]==[day] and
          d.get("data_source")=="mysql" and d.get("day")==day and d.get("state")=="available" and
          d["scope"]=="paired_battery_frames_v1" and d["complete_day"] and d["physical_verified"] is False,
          "paired day "+str(d.get("state")))
    box.locator(".battery-pair-peak").wait_for()
    elapsed = round((perf_counter()-start)*1000)
    check(d["observed"]==sum(d["excluded"].values())+d["pairs"] and
          d["pairs"]==sum(d["bms_missing"].values())+d["bms_frames"],"exclusions")
    metrics = box.locator("tbody tr[data-metric]").evaluate_all(
        "rows=>Object.fromEntries(rows.map(r=>[r.dataset.metric,Array.from(r.cells,c=>c.textContent).slice(1)]))")
    check(len(metrics)==10 and set(metrics)==set(d["stats"]), "statistics rows")
    for key,cells in metrics.items():
        stat = d["stats"][key]
        check(stat["n"]==(d["bms_frames"] if "charge" in key else d["pairs"]), key+" denominator")
        check(cells[-1]==str(stat["n"]) and cells[-2]==(str(stat["zeros"]) if stat["n"] else "—"),key+" counts")
        for value,k in zip(cells[:3],("low","mean","high"),strict=True):
            if stat[k] is None:
                check(value=="—",key+" gap")
            else:
                shown = num("".join(value.split()).replace(",","."))
                check(abs(shown-num(stat[k]))<=Decimal(".0005"),key+" DOM")
    emit("BATTERY_STATS",day=day,ready_ms=elapsed,pairs=d["pairs"],excluded=d["excluded"],
         bms=d["bms_frames"],bms_missing=d["bms_missing"],opposing=d["opposing"],
         net_w=d["stats"]["net_w"],net_a=d["stats"]["net_a"],physical_verified=False)
    field.fill("")
    check(box.locator("tbody").count()==0,"stale results")
    box.locator("summary").click()
    return d


if __name__ == "__main__":
    payload = Path(sys.argv[1]).read_bytes()
    check(sha256(payload).hexdigest()==DIGEST, "different #196 export")
    reference = from_wire(csv.DictReader(payload.decode("utf-8-sig").splitlines()))
    check(len(reference)==7960-37, "reference pairs")

    def accept(page, responses):
        page.goto(BASE+"/#/battery")
        page.locator(".battery-tabs").get_by_role("button",name="Енергетика",exact=True).click()
        report = exercise(page, DAY)
        verify(report, reference)
        emit("BATTERY_WIRE",pairs=len(reference),series=6,peak_frames=report["peak"]["frames"])
        check(report["bms_frames"]>0,"no paired master reports")

    main(accept)
