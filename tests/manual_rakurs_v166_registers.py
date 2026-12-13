"""One login. Read-only comparison of both device catalogs and stored extended transactions."""
import csv
from collections import Counter
from urllib.parse import parse_qs, urlencode, urlsplit

from manual_rakurs_v173_derived import BASE, check, emit, main


def exercise(page,slot,key,day):
    box=page.locator(f'.register-inventory[data-slot="{slot}"]')
    box.locator("summary").click()
    date=box.locator("input[type=date]")
    date.fill(day)
    with page.expect_response(lambda r: urlsplit(r.url).path=="/api/v1/modbus/extended-day") as res:
        box.get_by_role("button",name="Прочитати архів АКБ",exact=True).click()
    check(res.value.status==200 and res.value.request.method=="GET","archive HTTP")
    d=res.value.json()
    check(d.get("state") in ("available","empty") and d["data_source"]=="mysql"
          and d["scope"]=="extended_fc03_day_v1" and d["complete_day"] and d["day"]==day
          and d["device_key"]==key and d["slot"]==slot and d["module_identity_verified"] is False
          and d["protocol_support_verified"] is False,"archive scope "+str(d.get("state")))
    box.locator(".extended-counts").wait_for()
    check(sum(d["outcomes"].values())==d["frames"] and (d["state"]=="empty")==(d["frames"]==0),"totals")
    expected=[]
    counts=Counter()
    attempted,answered=set(),set()
    for r in d["ranges"]:
        counts.update(r["outcomes"])
        addresses=set(range(r["start"],r["start"]+r["count"]))
        attempted.update(addresses)
        if r["outcomes"].get("ok"):
            answered.update(addresses)
        for code,n in r["outcomes"].items():
            expected.append(list(map(str,[day,slot,r["start"],r["count"],code,n,r["last_at"],r["last_frame"]])))
    counts["unverified"]+=d["outcomes"].get("unverified",0)
    check(counts==Counter(d["outcomes"]) and len(attempted)==d["attempted_words"]
          and len(answered)==d["answered_words"],"ranges")
    rows=box.locator(".module-coverage tbody tr")
    check(rows.count()==len(d["modules"]) and box.locator(".extended-ranges tbody tr").count()==len(d["ranges"]),"tables")
    for i,m in enumerate(d["modules"]):
        words=set(m["addresses"])
        check(len(words & attempted)==m["attempted"] and len(words & answered)==m["answered"],"module accounting")
        check(rows.nth(i).locator("td").all_text_contents()==list(map(str,[m["group"],len(words),
              m["attempted"],m["answered"],f'{len(m["complete_field_keys"])} / {m["fields"]}'])),"module DOM")
    button=box.get_by_role("button",name="CSV запитів АКБ",exact=True)
    if expected:
        with page.expect_download() as download:
            button.click()
        data=list(csv.reader(download.value.path().read_text(encoding="utf-8-sig").splitlines()))
        check(data[0]==["day","slot","start","count","outcome","attempts","range_last_utc","range_last_frame"]
              and sorted(data[1:])==sorted(expected),"archive CSV")
    else:
        check(button.is_disabled(),"empty CSV")
    date.fill("")
    check(button.is_disabled() and not box.locator(".extended-counts").count(),"stale archive")
    box.locator("summary").click()
    emit("EXTENDED_DAY",slot=slot,day=day,frames=d["frames"],outcomes=d["outcomes"],
         attempted=len(attempted),answered=len(answered),csv_rows=len(expected),
         full_fields=sum(len(m["complete_field_keys"]) for m in d["modules"]),module_identity_verified=False)
    return d


def accept(page,responses):
    catalogs=[]
    def observe(response):
        url=urlsplit(response.url)
        if url.path=="/api/v1/modbus-fields" and "summary" not in parse_qs(url.query):
            catalogs.append(response)
    page.on("response",observe)
    page.goto(BASE+"/#/modbus")
    picker=page.locator("#device-select")
    page.locator(".register-inventory").wait_for()
    keys=picker.locator("option").evaluate_all("opts=>opts.map(o=>o.value)")
    check(len(set(keys))==len(keys)==2,"two devices")
    for slot,key in enumerate(keys,1):
        if picker.input_value()!=key:
            picker.select_option(key)
        page.locator(f'.register-inventory[data-slot="{slot}"]').wait_for()
        data=catalogs[-1].json()
        other=page.context.request.get(BASE+"/api/v1/parallel/modbus-fields?"+urlencode(dict(device=key)),max_redirects=0)
        check(other.status==200,"parallel catalog HTTP")
        twin=other.json()
        def structure(report):
            check(report["device_key"]==key and report["slot_no"]==slot and report["data_source"]=="mysql","selected device")
            return [(r["field_key"],r["registers_json"],r["selected_words"],r["binding_fc"],
                     r["binding_active"],r["overlap_words"],r["shared_active_words"]) for r in report["fields"]]
        inv=data["address_inventory"]
        check(structure(data)==structure(twin) and data["catalog"]==twin["catalog"]
              and inv["active_overlaps"]==twin["address_inventory"]["active_overlaps"],"API parity")
        check(not inv["invalid_fields"] and not inv["unresolved_active"] and inv["module_groups"]==20
              and inv["module_words"]==540 and inv["module_identity_verified"] is False,"catalog")
        select=page.get_by_label("Стан декодування",exact=True)
        for name,count in [("no_address",len(inv["empty_fields"])),
                           ("catalog_overlap",sum(bool(f["overlap_words"]) for f in data["fields"])),
                           ("active_overlap",sum(bool(f["shared_active_words"]) for f in data["fields"]))]:
            select.select_option(name)
            page.get_by_text("Знайдено параметрів: "+str(count),exact=True).wait_for()
        select.select_option("")
        refs={f["field_key"]:[f["value_decimal"],f["unit"],f["observed_at_utc"]] for f in data["fields"]
              if f["physical_verified"]==1 and f["field_key"] in {"p3_0021","p3_0161","p3_0027","p3_0028"}}
        emit("REGISTER_MAP",slot=slot,catalog=data["catalog"],active=data["coverage"]["active"],
             shared=inv["catalog_shared"],active_shared=inv["active_shared"],bound_words=inv["bound_fc_words"],
             verified_words=inv["verified_fc_words"],empty=inv["empty_fields"],status=inv["device_state"],battery=refs)
        d=exercise(page,slot,key,"2026-12-12")
        check([m["group"] for m in d["modules"]]==list(range(1,21))
              and sum(m["fields"] for m in d["modules"])==380
              and len(set().union(*(m["addresses"] for m in d["modules"])))==540,"module catalog")


if __name__=="__main__":
    main(accept)
