"""Read-only calculations from one complete, fresh physical paired batch.

No interpolation, latest-per-field joins, topology certification, loss
certification or equipment I/O. A new incomplete batch is never replaced
silently with an older batch. Evidence must match the enabled mapping revision
and the exact physical frame. The V90 branch-sum hypothesis remains provisional.
"""
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import re

from .modbus_wire import verify_read

SPANS = ((587, 8), (210, 8), (604, 105), (650, 10))
ORDER = tuple((did, address, count) for address, count in SPANS for did in (1, 2))
MAX_AGE = 120
MAX_PAIR_SKEW = 2
MAX_BATCH_SKEW = 5
UID = re.compile(r"(?:v96p_[0-9a-f]{32}_(0[1-8])|v100p_[0-9a-f]{32}_(0[1-4]))")
WIDE_SPANS = ((584,125),(210,8))
WIDE_ORDER = tuple((did,address,count) for address,count in WIDE_SPANS for did in (1,2))


def batch_layout(batch):
    if not isinstance(batch,str):
        return None
    if re.fullmatch(r"v96p_[0-9a-f]{32}",batch):
        return SPANS,ORDER
    if re.fullmatch(r"v100p_[0-9a-f]{32}",batch):
        return WIDE_SPANS,WIDE_ORDER
    return None
SOURCE = "rakurs_full_scan"
DECODER = "rakurs_verified_decoder"
FIELD_LAYOUT = {
    "p3_0154": (587, "V"), "p3_0155": (587, "%"),
    "p3_0156": (587, "W"), "p3_0160": (587, "A"),
    "p3_0161": (587, "Ah"),
    "p3_0119": (210, "A"),
    "p3_0168": (604, "W"), "p3_0179": (604, "W"),
    "p3_0184": (604, "W"), "p3_0194": (604, "W"),
    "p3_0200": (604, "W"), "p3_0219": (604, "W"),
    "p3_0220": (604, "W"),
    "p3_0221": (604, "W"), "p3_0222": (604, "W"),
    "p3_0223": (604, "W"), "p3_0224": (604, "W"),
    "p3_0211": (650, "W"),
}


def unavailable(reason, batch=None):
    return {"state": reason, "batch_id": batch, "physical_loss_verified": False,
            "aggregation_verified": False,
            "provisional_balance": {"state": "unavailable", "estimated": True,
                                    "physical_verified": False}}


def physical_pair(devices):
    if len(devices) != 2:
        return None
    pair = sorted(devices, key=lambda d: d["slot_no"])
    if any(d.get("kind") != "inverter" or d.get("member_verified") != 1
           or d.get("transport_verified") != 1 or not d.get("serial_number")
           or not d.get("device_key") for d in pair):
        return None
    if [(d["id"], d["slot_no"], d.get("modbus_address")) for d in pair] != [(1,1,1),(2,2,2)]:
        return None
    if len({d["serial_number"] for d in pair}) != 2 or len({d["device_key"] for d in pair}) != 2:
        return None
    return {d["id"]: d for d in pair}


def numeric(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def balance_flows(*, pv, load, battery_discharge, battery_charge,
                  grid_import, grid_export, generator_input, generator_reverse):
    """One directional balance in a common unit (kW or kWh).

    All magnitudes are nonnegative; callers explicitly decide source scope.
    Do not interpret the residual as measured loss or infer wiring/signs.
    """
    values=(pv,load,battery_discharge,battery_charge,grid_import,grid_export,
            generator_input,generator_reverse)
    if any(numeric(v) is None or numeric(v)<0 for v in values):
        raise ValueError("Missing or invalid directional magnitude")
    incoming=pv+battery_discharge+grid_import+generator_input
    outgoing=load+battery_charge+grid_export+generator_reverse
    return {"incoming":incoming,"outgoing":outgoing,"residual":incoming-outgoing}


def signed_power_balance(pv,load,bat,grid,gen):
    """Positive battery is discharge, positive grid import, positive GEN input."""
    flow=balance_flows(pv=pv,load=load,battery_discharge=max(0,bat),
                       battery_charge=max(0,-bat),grid_import=max(0,grid),
                       grid_export=max(0,-grid),generator_input=max(0,gen),
                       generator_reverse=max(0,-gen))
    threshold=max(Decimal("0.2"),Decimal("0.05")*max(flow["incoming"],flow["outgoing"]))
    return dict(flow,threshold=threshold,review=abs(flow["residual"])>threshold)


def provisional_balance(values, first, last):
    """Same V90 sign hypothesis, but only from one verified batch.

    Do not mix native grid reports with external CT fallback reports. Do not
    relabel this algebraic residual as conversion loss or a certified site total.
    """
    fail = {"state": "unavailable", "estimated": True, "physical_verified": False}
    selected = {}
    grid_sources = []
    for did in (1, 2):
        fields = values[did]
        def v(key):
            return fields.get(key, {}).get("value")
        pv = v("p3_0220")
        bat = v("p3_0156")
        load = v("p3_0211")
        native = [item["value"] for key, item in fields.items()
                  if item.get("signal_key") == "grid_power"
                  and FIELD_LAYOUT[key][0] == 604 and FIELD_LAYOUT[key][1] == "W"]
        if len(native) > 1:
            return dict(fail, reason="ambiguous_grid_source")
        grid = native[0] if native else v("p3_0179")
        grid_sources.append("native_grid_report" if native else "external_ct_report")
        if any(x is None or abs(x) > 120000 for x in (pv, bat, load, grid)):
            return dict(fail, reason="missing_or_invalid_power")
        if pv < 0 or load < 0:
            return dict(fail, reason="invalid_power_direction")
        selected[did] = dict(pv_power=pv, battery_power=bat, load_power=load, grid_power=grid)
    if len(set(grid_sources)) != 1:
        return dict(fail, reason="mixed_grid_sources")
    # External CT belongs to MASTER only, not two independent branches.
    # Do not publish a double-counted legacy estimate.
    if grid_sources[0]=="external_ct_report":
        return dict(fail,reason="external_ct_requires_master_policy")
    totals = {key: sum(selected[did][key] for did in (1,2)) / Decimal(1000)
              for key in selected[1]}
    pv, load, bat, grid = (totals[k] for k in
                           ("pv_power","load_power","battery_power","grid_power"))
    # Compatibility projection, explicitly not a full five-channel balance.
    flow=signed_power_balance(pv,load,bat,grid,Decimal(0))
    return {"state":"available", "estimated":True, "physical_verified":False,
            "source_count":2, "method":"paired_physical_branch_sum_hypothesis",
            "grid_source":grid_sources[0], "first_at":first, "at":last,
            "span_seconds":(last-first).total_seconds(),
            "totals":totals, "generator_included":False,
            "balance_scope":"four_channel_without_generator", **flow}


def topology_balance(values, first, last):
    """Explicit, uncommissioned site-boundary hypotheses from the same batch.

    GEN is the operator-selected MASTER report; CT is MASTER only. Native
    grid sums are a separate hypothesis, never silently substituted for CT.
    Signs and electrical boundary still require physical commissioning.
    """
    fail={"state":"unavailable","estimated":True,"physical_verified":False,
          "sign_verified":False,"method":"paired_master_gen_grid_hypotheses_v1"}
    def value(slot,key):
        return numeric(values.get(slot,{}).get(key,{}).get("value"))
    gen=value(1,"p3_0219")
    if gen is None or abs(gen)>120000:
        return dict(fail,reason="missing_or_invalid_master_gen")
    totals={}
    for key,field in (("pv_power","p3_0220"),("load_power","p3_0211"),("battery_power","p3_0156")):
        readings=[value(i,field) for i in (1,2)]
        if any(v is None or abs(v)>120000 for v in readings):
            return dict(fail,reason="missing_or_invalid_branch_power")
        if key!="battery_power" and any(v<0 for v in readings):
            return dict(fail,reason="invalid_branch_direction")
        totals[key]=sum(readings)/Decimal(1000)
    totals["generator_power"]=gen/Decimal(1000)
    def scenario(grid,source):
        if grid is None:
            return {"state":"unavailable","grid_source":source,"reason":"missing_or_ambiguous_grid"}
        t=dict(totals,grid_power=grid/Decimal(1000))
        pv,load,bat,g,generator=(t[k] for k in ("pv_power","load_power","battery_power","grid_power","generator_power"))
        return {"state":"available","grid_source":source,"totals":t,
                "generator_included":True,"balance_scope":"five_channel_site_hypothesis",
                **signed_power_balance(pv,load,bat,g,generator)}
    native=[]
    for slot in (1,2):
        matches=[numeric(item.get("value")) for key,item in values.get(slot,{}).items()
                 if item.get("signal_key")=="grid_power" and FIELD_LAYOUT.get(key)==(604,"W")]
        if len(matches)!=1 or matches[0] is None or abs(matches[0])>120000:
            native=[]
            break
        native.append(matches[0])
    ct=value(1,"p3_0179")
    if ct is not None and abs(ct)>120000:
        ct=None
    scenarios={"native":scenario(sum(native) if len(native)==2 else None,"native_branch_sum"),
               "master_ct":scenario(ct,"master_external_ct")}
    return dict(fail,state="available" if any(s["state"]=="available" for s in scenarios.values()) else "unavailable",
                first_at=first,at=last,span_seconds=(last-first).total_seconds(),
                generator_source="master_only",generator_sign_hypothesis="positive_input",
                grid_sign_hypothesis="positive_import",battery_sign_hypothesis="positive_discharge",
                branch_aggregation_verified=False,scenarios=scenarios)


def battery_summary(values):
    local = []
    for did in (1,2):
        fields=values[did]
        v=[fields.get(k,{}).get("value") for k in ("p3_0154","p3_0160","p3_0156")]
        if any(x is None for x in v) or not 40 <= v[0] <= 80:
            return {"state":"missing", "current_a":None, "power_w":None,
                    "bms_current_a":None, "bms_residual_a":None}
        voltage,current,power=v
        local.append({"device_id":did,"voltage_v":voltage,"current_a":current,
                      "power_w":power,"p_minus_ui_w":power-voltage*current})
    current=sum(x["current_a"] for x in local)
    power=sum(x["power_w"] for x in local)
    bms=values[1].get("p3_0119",{}).get("value")
    return {"state":"available","current_a":current,"power_w":power,
            "bms_current_a":bms,"bms_residual_a":None if bms is None else bms-current,
            "local":local,"physical_loss_verified":False}


def build_report(devices, batch, frames, raw, evidence, now, *, site_fields=False):
    field_layout=FIELD_LAYOUT
    if site_fields:
        from .site_measurement import evidence_layout
        field_layout={**FIELD_LAYOUT,**evidence_layout()}
    pair=physical_pair(devices)
    if pair is None:
        return unavailable("unverified_pair",batch)
    layout=batch_layout(batch)
    if layout is None:
        return unavailable("invalid_batch",batch)
    spans,order=layout
    nframes=len(order)
    wide=spans==WIDE_SPANS
    if len(frames)!=nframes:
        return unavailable("incomplete_batch",batch)
    frames=sorted(frames,key=lambda f:f["poll_uid"])
    if [f["poll_uid"] for f in frames] != [f"{batch}_{n:02d}" for n in range(1,nframes+1)]:
        return unavailable("invalid_batch_identity",batch)
    if [(f["device_id"],f["start_address"],f["requested_count"]) for f in frames]!=list(order):
        return unavailable("invalid_batch_layout",batch)
    if len({f["frame_id"] for f in frames})!=nframes or len({f["poll_id"] for f in frames})!=nframes:
        return unavailable("duplicate_frame",batch)
    stamps=[f["captured_at_utc"] for f in frames]
    if any(not isinstance(t,datetime) for t in stamps):
        return unavailable("invalid_time",batch)
    if stamps!=sorted(stamps) or stamps[-1]>now or now-stamps[0]>timedelta(seconds=MAX_AGE):
        return unavailable("stale_or_invalid_time",batch)
    skew_slots=(("battery",0),("bms",2),("ac",0),("load",0)) if wide else (("battery",0),("bms",2),("ac",4),("load",6))
    skews={name:(stamps[i+1]-stamps[i]).total_seconds() for name,i in skew_slots}
    duration=(stamps[-1]-stamps[0]).total_seconds()
    bms_skew=(stamps[2]-stamps[0]).total_seconds()
    if max(skews.values())>MAX_PAIR_SKEW or duration>MAX_BATCH_SKEW or bms_skew>5:
        return unavailable("unaligned_batch",batch)
    by_id={f["frame_id"]:f for f in frames}
    samples=defaultdict(list)
    for item in raw:
        samples[item["frame_id"]].append(item)
    try:
        if len({f["transport"] for f in frames})!=1:
            raise ValueError("Mixed transports")
        for f in frames:
            did=f["device_id"]
            if (f["serial_number"]!=pair[did]["serial_number"] or f["slave_id"]!=did
                    or f["function_code"]!=3 or f["status"]!="ok" or f["quality"]!="good"
                    or f["ingest_source"]!=SOURCE or f["transport"] not in ("gateway","modbus-tcp")):
                raise ValueError("Physical metadata mismatch")
            seq=sorted(samples[f["frame_id"]],key=lambda r:r["register_address"])
            if [r["register_address"] for r in seq]!=list(range(f["start_address"],f["start_address"]+f["requested_count"])):
                raise ValueError("Raw register coverage mismatch")
            if any(r["device_id"]!=did or r["poll_id"]!=f["poll_id"]
                   or r["observed_at_utc"]!=f["captured_at_utc"] or r["function_code"]!=3
                   or r["quality"]!="good" or r["ingest_source"]!=SOURCE for r in seq):
                raise ValueError("Raw provenance mismatch")
            verify_read(transport=f["transport"],wire_format="rtu" if f["transport"]=="gateway" else None,
                        slave=did,fc=3,address=f["start_address"],count=f["requested_count"],
                        status="ok",request=bytes(f["request_bytes"]),response=bytes(f["response_bytes"]),
                        words=[r["raw_uint16"] for r in seq],bits=[])
    except (ValueError,TypeError,KeyError,ArithmeticError):
        return unavailable("wire_verification_failed",batch)
    values={1:{},2:{}}
    for item in evidence:
        f=by_id.get(item["frame_id"])
        key=item["field_key"]
        layout=field_layout.get(key)
        if f is None or layout is None:
            continue
        expected_address=584 if wide and layout[0]!=210 else layout[0]
        if expected_address!=f["start_address"]:
            continue
        did=f["device_id"]
        value=numeric(item["value_decimal"])
        if (item["device_id"]!=did or item["poll_id"]!=f["poll_id"]
                or item["observed_at_utc"]!=f["captured_at_utc"] or item["quality"]!="good"
                or item["ingest_source"]!=DECODER or item["unit"]!=layout[1]
                or not re.fullmatch(r"[0-9a-f]{64}",str(item["mapping_revision"]))
                or value is None or (key in {"p3_0113","p3_0114","p3_0115","p3_0116","p3_0117","p3_0118","p3_0119","v1053_0217"} and did!=1)):
            continue
        if key in values[did]:
            return unavailable("duplicate_field_evidence",batch)
        values[did][key]={"value":value,"unit":item["unit"],"frame_id":f["frame_id"],
                          "observed_at_utc":f["captured_at_utc"],
                          "mapping_revision":item["mapping_revision"],"signal_key":item["signal_key"]}
    report={"state":"available","batch_id":batch,"device_keys":[pair[n]["device_key"] for n in (1,2)],
            "first_at":stamps[0],"at":stamps[-1],"span_seconds":duration,
            "capture_layout":"wide_v100" if wide else "legacy_v96",
            "core_span_seconds":(stamps[1]-stamps[0]).total_seconds() if wide else duration,
            "pair_skew_seconds":skews,"battery_bms_skew_seconds":bms_skew,
            "frame_ids":[f["frame_id"] for f in frames],"wire_verified":True,
            "aggregation_verified":False,"physical_loss_verified":False,
            "devices":[{"device_id":n,"fields":values[n]} for n in (1,2)],
            "battery":battery_summary(values),
            "provisional_balance":provisional_balance(values,stamps[0],stamps[1] if wide else stamps[-1]),
            "topology_balance":topology_balance(values,stamps[0],stamps[1] if wide else stamps[-1])}
    if site_fields:
        from .site_measurement import GROUPS
        addresses={a for _,_,primary,alternate in GROUPS.values() for a in (*primary,*alternate)}
        addresses.update(range(598,601))
        addresses.update(range(609,616))
        addresses.update((621,661,662,663))
        addresses.update(range(672,684))
        report["raw_diagnostics"]=[{"device_id":r["device_id"],"frame_id":r["frame_id"],
            "poll_id":r["poll_id"],"observed_at_utc":r["observed_at_utc"],
            "address":r["register_address"],"uint16":r["raw_uint16"],
            "int16_candidate":r["raw_uint16"]-65536 if r["raw_uint16"]>=32768 else r["raw_uint16"]}
            for r in raw if r["register_address"] in addresses]
    return report


def load_paired_snapshot(query, devices, now, *, site_fields=False, batch_uid=None):
    """Four bounded SQL reads, using exact UIDs and frame IDs after discovery."""
    pair=physical_pair(devices)
    if pair is None:
        return unavailable("unverified_pair")
    # Only the commissioned pair owns this endpoint. Bound discovery by
    # device and time; exact UID reads below still reject foreign frames.
    if batch_uid is None:
        latest=query("SELECT poll_uid FROM rakurs_modbus_poll_runs FORCE INDEX (ix_modbus_poll_device_time) "
                     "WHERE device_id IN (%s,%s) AND observed_at_utc BETWEEN %s AND %s "
                     "AND (LEFT(poll_uid,5)='v96p_' OR LEFT(poll_uid,6)='v100p_') ORDER BY id DESC LIMIT 1",
                     (*pair,now-timedelta(seconds=MAX_AGE),now))
        if not latest:
            return unavailable("no_fresh_batch")
        uid=latest[0]["poll_uid"]
    else:
        # The historical caller explicitly discovers a completed wide batch.
        # The normal live discovery, CRC, time and identity gates stay intact.
        if not isinstance(batch_uid,str) or not re.fullmatch(r"v100p_[0-9a-f]{32}_04",batch_uid):
            return unavailable("invalid_completed_batch_uid")
        uid=batch_uid
    if not isinstance(uid,str) or not UID.fullmatch(uid):
        return unavailable("invalid_batch_identity")
    batch=uid.rsplit("_",1)[0]
    spans,order=batch_layout(batch)
    nframes=len(order)
    nwords=2*sum(count for _,count in spans)
    uids=tuple(f"{batch}_{n:02d}" for n in range(1,nframes+1))
    marks=",".join(["%s"]*nframes)
    frames=query("SELECT p.poll_uid,f.id AS frame_id,p.id AS poll_id,p.device_id,d.serial_number,"
                 "p.slave_id,p.transport,p.quality,p.ingest_source,f.captured_at_utc,f.function_code,"
                 "f.start_address,f.requested_count,f.status,f.request_bytes,f.response_bytes "
                 "FROM rakurs_modbus_frames f JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
                 "JOIN rakurs_devices d ON d.id=p.device_id "
                 "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                 "WHERE p.poll_uid IN ("+marks+") ORDER BY p.poll_uid LIMIT "+str(nframes+1),uids)
    if len(frames)!=nframes:
        return unavailable("incomplete_batch",batch)
    ids=tuple(f["frame_id"] for f in frames)
    raw=query("SELECT frame_id,poll_id,device_id,register_address,raw_uint16,observed_at_utc,"
              "function_code,quality,ingest_source FROM rakurs_modbus_register_samples "
              "WHERE frame_id IN ("+marks+") ORDER BY frame_id,register_address LIMIT "+str(nwords+1),ids)
    # Layout-specific exact word coverage; extra row detects overflow.
    if len(raw)!=nwords:
        return unavailable("raw_coverage_mismatch",batch)
    field_layout=FIELD_LAYOUT
    limit=128
    if site_fields:
        from .site_measurement import evidence_layout
        field_layout={**FIELD_LAYOUT,**evidence_layout()}
        limit=256
    evidence=query("SELECT e.frame_id,e.poll_id,e.device_id,e.observed_at_utc,e.mapping_revision,"
                   "f.field_key,f.unit,s.value_decimal,s.quality,s.ingest_source,sg.signal_key "
                   "FROM rakurs_decoded_evidence e FORCE INDEX (fk_decoder_evidence_frame) "
                   "STRAIGHT_JOIN rakurs_decoder_bindings b ON b.device_id=e.device_id AND b.field_id=e.field_id "
                   "AND b.enabled=1 AND b.mapping_revision=e.mapping_revision AND b.signal_id <=> e.signal_id "
                   "STRAIGHT_JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                   "STRAIGHT_JOIN rakurs_modbus_fields f ON f.id=e.field_id "
                   "STRAIGHT_JOIN rakurs_modbus_field_samples s ON s.device_id=e.device_id AND s.field_id=e.field_id "
                   "AND s.observed_at_utc=e.observed_at_utc "
                   "LEFT JOIN rakurs_signals sg ON sg.id=b.signal_id "
                   "WHERE e.frame_id IN ("+marks+") AND f.field_key IN ("+
                   ",".join(["%s"]*len(field_layout))+") AND s.quality='good' "
                   "AND s.ingest_source='rakurs_verified_decoder' LIMIT "+str(limit+1),ids+tuple(field_layout))
    if len(evidence)>limit:
        return unavailable("evidence_overflow",batch)
    return build_report(devices,batch,frames,raw,evidence,now,**({"site_fields":True} if site_fields else {}))


# Live publication is stricter than the historical wire report: all five
# values per device must belong to its exact wide core frame. Never fill
# missing fields from independently selected latest readings.
CORE_KEYS = ("pv_power", "load_power", "grid_power", "battery_power", "battery_soc")


def coherent_core(report):
    if (report.get("state") != "available" or report.get("wire_verified") is not True
            or report.get("capture_layout") != "wide_v100"):
        return None
    frame_ids = report.get("frame_ids", ())
    keys = report.get("device_keys", ())
    devices = report.get("devices", ())
    if len(frame_ids) != 4 or len(keys) != 2 or len(devices) != 2:
        return None
    if tuple(keys) != ("deye_inverter_1", "deye_inverter_2"):
        return None
    result = {}
    for index, device in enumerate(devices):
        if device.get("device_id") != index + 1:
            return None
        fields = device.get("fields", {})
        grid = [key for key, item in fields.items()
                if item.get("signal_key") == "grid_power"
                and FIELD_LAYOUT.get(key) == (604, "W")]
        # This commissioned pair uses the native grid report. Never substitute
        # external CT values while its native evidence is still being decoded.
        if len(grid) != 1:
            return None
        definitions = (
            ("pv_power", "p3_0220", "Генерація PV", "W", "кВт"),
            ("load_power", "p3_0211", "Навантаження · звіт", "W", "кВт"),
            ("grid_power", grid[0], "Мережа · звіт", "W", "кВт"),
            ("battery_power", "p3_0156", "АКБ · звіт", "W", "кВт"),
            ("battery_soc", "p3_0155", "SOC АКБ", "%", "%"),
        )
        values = {}
        stamps = set()
        for signal, field, label, source_unit, unit in definitions:
            item = fields.get(field, {})
            value = numeric(item.get("value"))
            stamp = item.get("observed_at_utc")
            if (value is None or item.get("unit") != source_unit
                    or item.get("frame_id") != frame_ids[index]
                    or not isinstance(stamp, datetime)):
                return None
            stamps.add(stamp)
            row = dict(signal_key=signal, field_key=field, label_uk=label,
                       device_key=keys[index], unit=unit, quality="good",
                       ingest_source=DECODER, register_verified=True,
                       value_decimal=value / (1000 if source_unit == "W" else 1),
                       observed_at_utc=stamp, frame_id=frame_ids[index],
                       mapping_revision=item.get("mapping_revision"),
                       paired_batch_id=report.get("batch_id"),
                       source_scope="paired_core")
            if signal in ("load_power", "grid_power", "battery_power"):
                row.update(report_only=True, sign_verified=False)
            values[signal] = row
        if len(stamps) != 1:
            return None
        result[keys[index]] = values
    return result


def load_live_paired_snapshot(query, devices, *, clock=None, pause=None,
                              attempts=6,site_fields=False):
    """Bounded retries of the newest batch; no fallback to an older batch.

    Capture and decoding proceed independently. A verified wire report is
    not yet a publishable live snapshot until its exact core evidence exists.
    Other physical validation errors are never retried or suppressed.
    """
    from datetime import timezone
    from time import sleep
    clock = clock or (lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    pause = pause or sleep
    if not 1 <= attempts <= 6:
        raise ValueError("invalid live snapshot retry budget")
    for attempt in range(attempts):
        report = load_paired_snapshot(query, devices, clock(),**({"site_fields":True} if site_fields else {}))
        state = report.get("state")
        core = coherent_core(report)
        if core is not None:
            return dict(report, core=core, core_state="available",
                        read_attempts=attempt + 1)
        if state == "available":
            if report.get("capture_layout") != "wide_v100":
                return dict(unavailable("unaligned_core", report.get("batch_id")),
                            core_state="unavailable", read_attempts=attempt + 1)
            report = unavailable("awaiting_core_evidence", report.get("batch_id"))
            state = report["state"]
        if state not in ("incomplete_batch", "awaiting_core_evidence"):
            break
        if attempt + 1 < attempts:
            pause(0.4)
    return dict(report, core_state="unavailable", read_attempts=attempt + 1)


def apply_coherent_core(devices, report, annotate, now):
    """Independent latest measurements remain separate, never masquerade as core."""
    core = report.get("core") or {}
    for device in devices:
        values = device["values"]
        independent = {key: values.pop(key) for key in CORE_KEYS if key in values}
        device["independent_core"] = independent
        device["paired_core_state"] = report.get("core_state", "unavailable")
        for key, sample in core.get(device["device_key"], {}).items():
            row = dict(sample)
            annotate(row, now)
            values[key] = row
