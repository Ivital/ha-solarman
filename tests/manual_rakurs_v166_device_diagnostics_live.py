"""One targeted authenticated acceptance of the new diagnostic sections."""
from urllib.parse import urlsplit
from manual_rakurs_v173_derived import BASE, check, emit, main

INVERTER={f"p3_{n:04d}" for n in (*range(1,13),*range(146,153))}
BMS={f"p3_{n:04d}" for n in range(122,126)}

def inspect(page,scope,slot,expected):
    box=page.locator(f'.device-diagnostics[data-scope="{scope}"][data-slot="{slot}"]')
    box.locator("summary").click()
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/device/diagnostics",timeout=30000) as req:
        box.get_by_role("button",name="Прочитати діагностику").click()
    response=req.value
    check(response.status==200,"diagnostic HTTP")
    data=response.json()
    check(data["method"]=="device-diagnostics-archive-v1" and data["data_source"]=="mysql"
          and data["scope"]==scope and data["slot"]==slot and data["device_key"]==f"deye_inverter_{slot}","source")
    check(all(data[k] is False for k in ("atomic_snapshot","firmware_semantics_verified","physical_state_verified","control_commands")),"scope")
    check(set(data["fields"])==expected,"inventory")
    box.locator("[data-diagnostic-key]").first.wait_for()
    check(box.locator("[data-diagnostic-key]").count()==len(expected),"DOM inventory")
    for key,record in data["fields"].items():
        row=box.locator(f'[data-diagnostic-key="{key}"]')
        check(record["state"] in ("fresh","archived"),"missing expected evidence "+key)
        check(row.get_attribute("data-state")==record["state"] and row.get_attribute("data-value")==record["value"]
              and row.get_attribute("data-frame-id")==str(record["frame_id"]),"DOM parity "+key)
        if record["kind"]=="mask":
            wanted=[i for i in range(16*len(record["addresses"])) if int(record["value"],16)&(1<<i)]
            check(record["active_bits"]==wanted,"mask parity "+key)
            check(row.get_by_text("Установлені біти: "+(", ".join(map(str,wanted)) if wanted else "немає"),exact=True).count()==1,"mask display")
        if key=="p3_0002":
            check(row.get_by_text("Транспортний Unit ID: "+str(data["transport_unit_id"]),exact=True).count()==1,"transport address")
    emit("DEVICE_DIAGNOSTICS_DOM",scope=scope,slot=slot,fields=len(expected),
         transport_unit_id=data["transport_unit_id"],physical_verified=False)

def accept(page,_responses):
    page.goto(BASE+"/#/inverter")
    picker=page.locator("#device-select")
    for slot in (1,2):
        key=f"deye_inverter_{slot}"
        if picker.input_value()!=key:
            picker.select_option(key)
        inspect(page,"inverter",slot,INVERTER)
    page.goto(BASE+"/#/battery")
    page.locator(".battery-tabs").get_by_role("button",name="BMS",exact=True).click()
    inspect(page,"bms",1,BMS)

if __name__=="__main__":
    main(accept)
    print("RAKURS_V166_DEVICE_DIAGNOSTICS_LIVE=PASS G7=OPEN")
