"""Read-only live acceptance of register policy and reference GEN/mode evidence."""
from collections import Counter
from urllib.parse import urlsplit
from manual_rakurs_v173_derived import BASE, check, emit, main


def accept(page,_responses):
    catalogs=[]
    def observe(r):
        u=urlsplit(r.url)
        if u.path=="/api/v1/modbus-fields" and "summary" not in u.query and r.status==200:
            catalogs.append(r)
    page.on("response",observe)
    page.goto(BASE+"/#/modbus")
    picker=page.locator("#device-select")
    page.locator(".register-policy").wait_for(timeout=60000)
    for slot in (1,2):
        key=f"deye_inverter_{slot}"
        if picker.input_value()!=key:
            picker.select_option(key)
        box=page.locator(f'.register-policy[data-slot="{slot}"]')
        box.wait_for(timeout=60000)
        data=catalogs[-1].json()
        check(data["slot_no"]==slot and data["device_key"]==key and data["data_source"]=="mysql","catalog source")
        fields={f["field_key"]:f for f in data["fields"]}
        policy=data["register_policy"]
        check(len(fields)==data["count"] and len(fields)>=624,"catalog inventory")
        check(policy["method"]=="reference_register_policy_v1" and not policy["firmware_semantics_verified"] and not policy["gen_port_role_verified"] and not policy["acquisition_changed"],"policy scope")
        check(policy["limits_seconds"]=={"identity":300,"settings":600,"telemetry":120},"age budgets")
        counts=Counter((f["register_policy"]["class"],f["register_policy"]["state"]) for f in fields.values())
        for category,stats in policy["counts"].items():
            row=box.locator(f'[data-policy-class="{category}"]')
            cells=row.locator("td").all_text_contents()
            check(len(cells)==9 and int(cells[2])==stats["total"],"class DOM")
            states=("within_budget","over_budget","verified_unclassified","unverified","missing","invalid_time")
            check(sum(stats[k] for k in states)==stats["total"],"class balance")
            for i,k in enumerate(states,3):
                check(int(cells[i])==stats[k]==counts[(category,k)],"class state parity")
        check(sum(c["total"] for c in policy["counts"].values())==len(fields),"catalog balance")
        verified=0
        for item in policy["focus"]:
            f=fields[item["field_key"]]
            row=box.locator("[data-policy-field]").filter(has=page.locator("td"))
            # Match via exact field-key attribute rather than a localized label.
            row=box.locator(f'[data-policy-field="{item["field_key"]}"]')
            check(row.count()==1 and row.get_attribute("data-evidence-verified")==str(item["evidence_verified"]).lower(),"focus DOM")
            if item["evidence_verified"]:
                check(f["physical_verified"]==1 and bool(f["selected_words"]) and item["frame_id"]==f["evidence_frame_id"] and item["poll_id"]==f["evidence_poll_id"] and item["mapping_revision"]==f["evidence_mapping_revision"],"focus evidence")
                check(item["value_decimal"]==f["value_decimal"] and item["value_text"]==f["value_text"],"focus value")
                verified+=1
            else:
                check(all(item[k] is None for k in ("value_decimal","value_text","frame_id","poll_id")),"unverified leak")
        emit("REGISTER_POLICY_PASS",slot=slot,fields=len(fields),counts=policy["counts"],
             focus=len(policy["focus"]),verified_focus=verified,
             role_candidates=[dict(addresses=i["addresses"],value=i["value_text"] if i["value_text"] is not None else i["value_decimal"],
                                   evidence=i["evidence_verified"],state=i["policy"]["state"])
                              for i in policy["focus"] if "gen_port_role" in i["roles"] or "work_mode" in i["roles"] or "device_state" in i["roles"]],
             firmware_semantics_verified=False,gen_port_role_verified=False)


if __name__=="__main__":
    main(accept)
    print("RAKURS_V166_REGISTER_POLICY=PASS G7=OPEN")
