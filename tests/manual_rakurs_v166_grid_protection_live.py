"""Live targeted API-to-DOM grid protection configuration check."""
from decimal import Decimal
from urllib.parse import urlsplit
from manual_rakurs_v173_derived import BASE, check, emit, main

ADDRESSES={138,180,183,185,186,187,188}


def accept(page,_responses):
    page.goto(BASE+"/#/grid")
    box=page.locator(".grid-protection-settings")
    box.locator("summary").click()
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/grid/protection-settings",timeout=30000) as capture:
        box.get_by_role("button",name="Прочитати налаштування").click()
    response=capture.value
    check(response.status==200,"Grid protection HTTP")
    data=response.json()
    check(data["method"]=="grid-protection-archive-v1" and data["data_source"]=="mysql","Source")
    check(data["age_limit_seconds"]==600 and all(data[k] is False for k in
        ("atomic_snapshot","voltage_basis_verified","firmware_semantics_verified",
         "physical_protection_verified","reconnect_observed","history_thresholds_changed","control_commands")),"Scope")
    check(set(data["slots"])=={"1","2"},"Slots")
    check(all(set(map(int,rows))==ADDRESSES for rows in data["slots"].values()),"Inventory")
    box.locator("[data-protection-address='180']").wait_for()
    check(box.locator("[data-protection-address]").count()==7,"DOM inventory")
    seen=0
    for address in sorted(ADDRESSES):
        row=box.locator(f"[data-protection-address='{address}']")
        for slot in ("1","2"):
            r=data["slots"][slot][str(address)]
            cell=row.locator(f"[data-slot='{slot}']")
            check(r["state"]=="fresh" and 0<=r["age_seconds"]<=600,"Fresh setting")
            check(cell.get_attribute("data-state")==r["state"] and cell.get_attribute("data-value")==str(r["value"])
                  and cell.get_attribute("data-frame-id")==str(r["frame_id"]),"DOM evidence")
            seen+=1
        comparison=data["comparisons"][str(address)]
        check(row.locator("[data-comparison]").get_attribute("data-comparison")==comparison["state"],"Pair DOM")
    emit("GRID_PROTECTION_DOM",fields=seen,comparisons=7,reconnect_seconds={s:data["slots"][s]["180"]["value"] for s in ("1","2")},
        physical_verified=False,history_thresholds_changed=False)


if __name__=="__main__":
    main(accept)
    print("RAKURS_V166_GRID_PROTECTION_LIVE=PASS G7=OPEN")
