"""V170 canonical, read-only measurement contract.

Decoded evidence is a report, not proof of physical boundary or polarity.
No implicit substitution between native CT, external CT, grid, output or UPS.
"""
from decimal import Decimal as D
from .paired_snapshot import numeric

# (phase fields, total field, primary candidate addresses, alternate addresses).
GROUPS={
    "internal_ct": (("p3_0165","p3_0166","p3_0167"),"p3_0168",(604,605,606,607),(700,701,702,703)),
    "external_ct": (("p3_0176","p3_0177","p3_0178"),"p3_0179",(616,617,618,619),(705,706,707,708)),
    "grid": (("p3_0181","p3_0182","p3_0183"),"p3_0184",(622,623,624,625),(687,688,689,690)),
    "output": (("p3_0191","p3_0192","p3_0193"),"p3_0194",(633,634,635,636),(691,692,693,694)),
    "ups": (("p3_0197","p3_0198","p3_0199"),"p3_0200",(640,641,642,643),(696,697,698,699)),
    "load_consumption": (("p3_0208","p3_0209","p3_0210"),"p3_0211",(650,651,652,653),(656,657,658,659)),
    "generator": (("p3_0216","p3_0217","p3_0218"),"p3_0219",(664,665,666,667),(668,669,670,671)),
}
PV_FIELDS={n:("p3_%04d"%(220+n),"p3_%04d"%(223+2*n),"p3_%04d"%(224+2*n)) for n in range(1,5)}

def evidence_layout():
    out={}
    for name,(phases,total,_,_) in GROUPS.items():
        for key in (*phases,total):
            out[key]=(650 if name=="load_consumption" else 604,"W")
    for base,unit,count,start in ((162,"V",3,598),(169,"Hz",1,604),(170,"A",6,604),
                                   (180,"%",1,604),(185,"V",3,604),(188,"A",3,604),
                                   (201,"V",3,604),(212,"Hz",1,650),(213,"V",3,604),
                                   (225,"V",1,604),(227,"V",1,604),(229,"V",1,604),(231,"V",1,604),
                                   (226,"A",1,604),(228,"A",1,604),(230,"A",1,604),(232,"A",1,604)):
        for n in range(base,base+count):
            out["p3_%04d"%n]=(start,unit)
    out.update({"p3_0113":(210,"V"),"p3_0114":(210,"V"),"p3_0115":(210,"A"),"p3_0116":(210,"A"),
                "p3_0117":(210,"%"),"p3_0118":(210,"V"),"v1053_0217":(210,"°C")})
    return out

def source_contract():
    result={
      "pv_power":{"unit":"kW","scope":"inverter_dc","fields":["p3_0220"],"aggregation":"sum_nonoverlap_hypothesis","sign":"nonnegative"},
      "load_power":{"unit":"kW","scope":"load_consumption","fields":["p3_0211"],"aggregation":"branch_sum_hypothesis","sign":"nonnegative"},
      "grid_power":{"unit":"kW","scope":"grid_boundary","fields":["p3_0168","p3_0184","p3_0179"],"aggregation":"native_or_master_ct_separate","sign":"positive_import_hypothesis"},
      "battery_power":{"unit":"kW","scope":"battery_branch","fields":["p3_0156"],"aggregation":"signed_sum_before_direction_split","sign":"positive_discharge_hypothesis"},
      "battery_soc":{"unit":"%","scope":"shared_battery","fields":["p3_0117","p3_0155"],"aggregation":"bms_report_or_separate_branch_reports","sign":"nonnegative"},
      "generator_power":{"unit":"kW","scope":"generator_port","fields":["p3_0219"],"aggregation":"master_report_hypothesis","sign":"positive_input_hypothesis"},
      "generator_energy_total":{"unit":"kWh","scope":"generator_counter","fields":["p3_0139"],"aggregation":"master_and_branch_sum_separate","sign":"nonnegative"},
    }
    for name,(phases,total,primary,alternate) in GROUPS.items():
        result[name+"_phase_reports"]={"unit":"W","scope":name,"fields":[*phases,total],
            "aggregation":"same_frame_phase_sum_and_reported_total_separate",
            "sign":"native_report_uncommissioned","primary_addresses":list(primary),
            "alternate_addresses":list(alternate),
            "source_slots":[1] if name in ("external_ct","generator") else [1,2],
            "secondary_reports":"diagnostic_only" if name in ("external_ct","generator") else "separate_branch"}
    result.update({
      "mppt_power":{"unit":"W","scope":"configured_mppt","fields":[PV_FIELDS[n][0] for n in PV_FIELDS],
          "aggregation":"sum_connected_trackers_per_inverter_only","sign":"nonnegative","source_slots":[1,2]},
      "bms_charge_limit":{"unit":"A","scope":"shared_bms","fields":["p3_0115"],
          "aggregation":"slot_1_report_only","sign":"nonnegative","source_slots":[1]},
      "bms_discharge_limit":{"unit":"A","scope":"shared_bms","fields":["p3_0116"],
          "aggregation":"slot_1_report_only","sign":"nonnegative","source_slots":[1]},
      "grid_phase_voltage":{"unit":"V","scope":"grid_terminal","fields":["p3_0162","p3_0163","p3_0164"],
          "aggregation":"three_phases_not_sum","sign":"nonnegative","source_slots":[1,2]},
    })
    for key,item in result.items():
        item.update(fallback="none",physical_boundary_verified=False,sign_verified=False,
                    live="paired_evidence" if key!="generator_energy_total" else "verified_counter",
                    history="explicit_source_scope",csv="preserve_source_scope")
    return result

def reading(fields,key,unit):
    r=fields.get(key)
    if not isinstance(r,dict) or r.get("unit")!=unit or numeric(r.get("value")) is None:
        return None
    return {**r,"field_key":key,"value":numeric(r["value"])}

def same_frame(rows):
    return bool(rows) and all(r is not None and r.get("frame_id") is not None and r.get("observed_at_utc") is not None for r in rows) and len({(r["frame_id"],r["observed_at_utc"]) for r in rows})==1

def phase_report(fields,name):
    phases,total,primary,alternate=GROUPS[name]
    p=[reading(fields,k,"W") for k in phases]
    t=reading(fields,total,"W")
    complete=same_frame([*p,t])
    return {"phases":p,"total":t,"primary_candidate_addresses":primary,
            "alternate_candidate_addresses":alternate,"same_frame":complete,
            "phase_sum_w":sum(r["value"] for r in p) if complete else None,
            "phase_residual_w":t["value"]-sum(r["value"] for r in p) if complete else None,
            "phase_positive_w":sum(max(D(0),r["value"]) for r in p) if complete else None,
            "phase_negative_magnitude_w":sum(max(D(0),-r["value"]) for r in p) if complete else None,
            "phase_mean_absolute_w":sum(abs(r["value"]) for r in p)/3 if complete else None,
            "simultaneous_opposite_directions":any(r["value"]<0 for r in p) and any(r["value"]>0 for r in p) if complete else None,
            "sign_verified":False,"physical_boundary_verified":False}

def voltage_observation(voltage):
    if not same_frame(voltage):return "unknown"
    values=[r["value"] for r in voltage]
    if any(v<0 or v>500 for v in values):return "invalid"
    if all(v<=5 for v in values):return "all_phases_near_zero"
    if all(v>=180 for v in values):return "all_phases_present"
    return "mixed_or_low_voltage"

def pv_reconciliation(devices,trackers):
    out=[]
    for d in devices:
        rows=[t["power"] for t in trackers if t["slot"]==d["slot"]]
        total=d["pv_total"]
        ok=bool(rows) and same_frame([*rows,total]) and all(r["value"]>=0 for r in [*rows,total])
        summed=sum(r["value"] for r in rows) if ok else None
        out.append({"slot":d["slot"],"configured_active_trackers":len(rows),
                    "state":"compared" if ok else "missing_or_unaligned",
                    "mppt_sum_w":summed,"reported_total_w":total["value"] if total is not None else None,
                    "reported_minus_mppt_sum_w":total["value"]-summed if ok else None,
                    "physical_topology_verified":False,"double_counted":False})
    return out

def bms_limits(fields):
    voltage=reading(fields,"p3_0118","V")
    result={}
    for label,key in (("charge","p3_0115"),("discharge","p3_0116")):
        current=reading(fields,key,"A")
        valid=same_frame([voltage,current]) and 40<=voltage["value"]<=80 and 0<=current["value"]<=1000
        result[label]={"current_report":current,"voltage_report":voltage,
            "state":"same_frame_report_estimate" if valid else "missing_or_unaligned",
            "reported_limit_kw":voltage["value"]*current["value"]/1000 if valid else None,
            "physical_limit_verified":False,"applied_to_controls":False}
    return result

def build(paired,topology=None):
    from .pv_profile import topology_summary
    base={"contract_version":1,"sources":source_contract(),"aggregation_verified":False,
          "physical_loss_verified":False,"sign_verified":False,"fallback":"none"}
    if paired.get("state")!="available" or paired.get("wire_verified") is not True:
        return {**base,"state":"unavailable","reason":paired.get("state"),"devices":[],"trackers":[]}
    fields={r["device_id"]:r["fields"] for r in paired.get("devices",[])}
    if set(fields)!={1,2}:
        return {**base,"state":"unavailable","reason":"pair_missing","devices":[],"trackers":[]}
    devices=[]
    for slot,f in sorted(fields.items()):
        voltage=[reading(f,"p3_%04d"%k,"V") for k in range(162,165)]
        freq=reading(f,"p3_0169","Hz")
        # Voltage availability is independent of active power. This is not
        # a calibrated grid-availability detector or outage journal.
        grid_voltage_state="unknown"
        if same_frame([*voltage,freq]):
            grid_voltage_state="voltage_present" if all(r["value"]>=180 for r in voltage) and 45<=freq["value"]<=55 else "outside_voltage_frequency_window"
        devices.append({"slot":slot,"groups":{name:phase_report(f,name) for name in GROUPS},
            "grid_voltage":voltage,"grid_frequency":freq,"grid_voltage_state":grid_voltage_state,
            "grid_phase_voltage_observation":voltage_observation(voltage),
            "grid_power_factor":reading(f,"p3_0180","%"),
            "internal_ct_current":[reading(f,"p3_%04d"%k,"A") for k in range(170,173)],
            "external_ct_current":[reading(f,"p3_%04d"%k,"A") for k in range(173,176)],
            "generator_voltage":[reading(f,"p3_%04d"%k,"V") for k in range(213,216)],
            "battery_soc":reading(f,"p3_0155","%"),"battery_voltage":reading(f,"p3_0154","V"),
            "battery_current":reading(f,"p3_0160","A"),"battery_power":reading(f,"p3_0156","W"),
            "pv_total":reading(f,"p3_0220","W")})
    trackers=[]
    if topology is not None:
        summary=topology_summary(topology)
        for t in summary["trackers"]:
            if not t["strings"]:continue
            slot,n=t["slot"],t["mppt"]
            power,voltage,current=PV_FIELDS[n]
            p,u,i=[reading(fields[slot],key,unit) for key,unit in ((power,"W"),(voltage,"V"),(current,"A"))]
            complete=same_frame([p,u,i])
            trackers.append({**t,"power":p,"voltage":u,"current":i,
                "same_frame":complete,"p_minus_ui_w":p["value"]-u["value"]*i["value"] if complete else None,
                "specific_w_per_kwp":p["value"]/D(str(t["kwp"])) if p is not None else None,
                "connected_by_inventory":True,"telemetry_scope":"mppt_aggregate"})
    return {**base,"state":"available","batch_id":paired.get("batch_id"),"first_at":paired.get("first_at"),
            "at":paired.get("at"),"devices":devices,"trackers":trackers,
            "topology_state":"configured" if topology is not None else "not_configured",
            "pv_reconciliation":pv_reconciliation(devices,trackers),
            "generator_source":{"slot":1,"current":"selected_master_report","counter_scope":"separate_branch_reports","port_role_verified":False},
            "battery_branch_summary":paired.get("battery"),
            "bms":{"source_slot":1,"source_scope":"master_report_hypothesis",
                   "soc":reading(fields[1],"p3_0117","%"),"voltage":reading(fields[1],"p3_0118","V"),
                   "current":reading(fields[1],"p3_0119","A"),"temperature":reading(fields[1],"v1053_0217","°C"),"soh":None,
                   "charge_voltage_report":reading(fields[1],"p3_0113","V"),"discharge_voltage_report":reading(fields[1],"p3_0114","V"),
                   "limits":bms_limits(fields[1]),"max_limits_fast_pair_available":False,"internal_refresh_verified":False},
            "balance":paired.get("topology_balance")}
