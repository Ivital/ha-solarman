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
    # 586 is only present in the wide core. Legacy battery reads start at 587.
    "p3_0153": (586, "°C"), "p3_0196": (604, "Hz"),
    **{f"p3_{k:04d}": (604, "V" if k % 2 else "A") for k in range(225, 233)},
    "p3_0154": (587, "V"), "p3_0155": (587, "%"),
    "p3_0156": (587, "W"), "p3_0160": (587, "A"),
    "p3_0161": (587, "Ah"),
    # Inverter power losses: same core frame, display-only beside the
    # balance residual. Never part of the balance arithmetic.
    "p3_0195": (587, "W"),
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


def failed_pair_poll(frame):
    """One archived request per UID. A failed exchange cannot finish by waiting for decode."""
    return (frame.get("poll_status") != "complete" or frame.get("quality") != "good"
            or frame.get("status") != "ok" or frame.get("request_count") != 1
            or frame.get("response_count") != 1 or frame.get("exception_count") != 0)


def load_paired_snapshot(query, devices, now, *, site_fields=False, batch_uid=None):
    """Four bounded reads, or three for an explicit wide batch identity."""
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
        # Exact wide batch, either historical or pinned at first live read.
        # _04 identifies the batch, not proof that frame four has arrived.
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
                 "p.status AS poll_status,p.request_count,p.response_count,p.exception_count,"
                 "p.slave_id,p.transport,p.quality,p.ingest_source,f.captured_at_utc,f.function_code,"
                 "f.start_address,f.requested_count,f.status,f.request_bytes,f.response_bytes "
                 "FROM rakurs_modbus_frames f JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
                 "JOIN rakurs_devices d ON d.id=p.device_id "
                 "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                 "WHERE p.poll_uid IN ("+marks+") ORDER BY p.poll_uid LIMIT "+str(nframes+1),uids)
    if any(failed_pair_poll(f) for f in frames):
        return unavailable("archived_poll_failed", batch)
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
                   "AND b.enabled=1 AND (b.mapping_revision=e.mapping_revision OR COALESCE(JSON_CONTAINS(b.identity_variants_json,JSON_OBJECT('base_revision',b.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1) AND b.signal_id <=> e.signal_id "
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


# Five pauses for at most six reads. Allow the observed decoder lag (>2 s)
# without changing the freshness limit, the number of reads or HTTP timeout.
CORE_RETRY_DELAYS = (0.35, 0.55, 0.8, 1.1, 1.5)


def _core_gaps(report):
    """Names only. A missing eligible field need not mean a decoder failure."""
    result = {}
    for device in report["devices"]:
        fields = device["fields"]
        missing = [name for name, key in (("pv_power", "p3_0220"), ("load_power", "p3_0211"),
                   ("battery_power", "p3_0156"), ("battery_soc", "p3_0155")) if key not in fields]
        if sum(item.get("signal_key") == "grid_power" and FIELD_LAYOUT.get(k) == (604, "W")
               for k, item in fields.items()) != 1:
            missing.append("grid_power")
        if missing:
            result[str(device["device_id"])] = missing
    return result


def load_live_paired_snapshot(query, devices, *, clock=None, pause=None,
                              attempts=6, site_fields=False):
    """Select the newest wide cycle once per request. Never search backwards.

    Capture and decode commit separately. Re-read only this cycle with the
    current clock and all physical and mapping checks. No cross-request cache.
    """
    from datetime import timezone
    from time import monotonic, sleep
    clock = clock or (lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    pause = pause or sleep
    if not 1 <= attempts <= 6:
        raise ValueError("invalid live snapshot retry budget")
    started = monotonic()
    trace = []
    options = {"site_fields": True} if site_fields else {}
    target = None
    for attempt in range(attempts):
        report = load_paired_snapshot(query, devices, clock(), **options)
        batch = report.get("batch_id")
        if target is not None and batch != target:
            report = unavailable("invalid_batch_identity", target)
        state = report["state"]
        step = {"elapsed_ms": round(1000*(monotonic()-started)), "state": state}
        trace.append(step)
        core = coherent_core(report)
        if core is not None:
            return dict(report, core=core, core_state="available",
                        read_attempts=len(trace), publication_trace=trace)
        if state == "available":
            if report.get("capture_layout") != "wide_v100":
                report = unavailable("unaligned_core", batch)
                step["state"] = report["state"]
                break
            step["missing"] = _core_gaps(report)
            report = unavailable("awaiting_core_evidence", batch)
            step["state"] = report["state"]
        if report["state"] not in ("incomplete_batch", "awaiting_core_evidence"):
            break
        if not isinstance(batch, str) or not re.fullmatch(r"v100p_[0-9a-f]{32}", batch):
            break
        target = batch
        options["batch_uid"] = target + "_04"
        if attempt + 1 < attempts:
            delay = CORE_RETRY_DELAYS[attempt]
            if monotonic()-started+delay > 6:
                break
            pause(delay)
    return dict(report, core_state="unavailable", read_attempts=len(trace),
                publication_trace=trace)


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


# Explicit engineering review; not called by live snapshot or acquisition.
WIDE_REVIEW_MAX_BINDINGS=2000
WIDE_REVIEW_UID=re.compile(r"v100p_[0-9a-f]{32}_04")

def compare_wide_binding(binding, frame, decoded, stored):
    """Distinguish absent/invalid evidence from actual mismatch."""
    from .verified_decode import dashboard_value,parse_json
    evidence=stored.get("evidence_frame_id")
    present=stored.get("sample_stamp") is not None
    if decoded is None:
        return "PARTIAL","identity_or_mapping_not_confirmed"
    if decoded["state"]!="good":
        if present or evidence is not None:
            return "FAIL","invalid_raw_has_persisted_value"
        return "PARTIAL",decoded["state"]
    if not present or evidence is None:
        return "PARTIAL","exact_sample_or_evidence_missing"
    if (stored["evidence_frame_id"]!=frame["frame_id"] or
            stored["evidence_poll_id"]!=frame["poll_id"] or
            stored["evidence_revision"]!=decoded["mapping_revision"] or
            stored["evidence_signal_id"]!=binding["signal_id"] or
            stored["sample_stamp"]!=frame["captured_at_utc"] or
            stored["sample_quality"]!="good" or stored["sample_source"]!=DECODER):
        return "FAIL","provenance_mismatch"
    if (stored["sample_decimal"]!=decoded["value_decimal"] or
            stored["sample_text"]!=decoded["value_text"] or
            parse_json(stored["sample_words"])!=decoded["words"]):
        return "FAIL","decoded_field_mismatch"
    if binding["signal_id"] is not None:
        expected=dashboard_value(decoded["value_decimal"],binding["field_unit"],binding["signal_unit"])
        if stored.get("signal_stamp") is None:
            return "PARTIAL","dashboard_sample_missing"
        if (stored["signal_stamp"]!=frame["captured_at_utc"] or
                stored["signal_decimal"]!=expected or
                stored["signal_quality"]!="good" or stored["signal_source"]!=DECODER):
            return "FAIL","dashboard_sample_mismatch"
    return "PASS","exact_raw_decode_db_match"


def wide_cycle_report(m, cycle=None, *, archived=False, budget_seconds=10):
    """Operator review of one exact completed cycle using today's bindings.

    Archive mode checks the cycle against its own end time, never against a
    fake live freshness clock. All live callers continue to use real UTC.
    The request owns the connection, rolls back and restores session limits.
    """
    from collections import Counter
    from time import monotonic
    from .decoder_worker import FRAME_SQL, verified_frame, identity_for
    from .verified_decode import binding_span,decode_binding,parse_json,DecodeError
    begin=monotonic()
    def check_budget():
        if monotonic()-begin>budget_seconds:
            raise TimeoutError("V173 evidence budget exceeded")

    db=m.conn()
    with db.cursor() as cur:
        cur.execute("SELECT @@session.max_execution_time AS limit_ms")
        old_limit=cur.fetchone()["limit_ms"]
        try:
            cur.execute("SET SESSION MAX_EXECUTION_TIME=1500")
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            now=m.one("SELECT UTC_TIMESTAMP(6) AS utc")["utc"]
            devices=m.parallel_registered_devices()
            if physical_pair(devices) is None:
                return {"state":"PARTIAL","reason":"unverified_pair"}
            if cycle is None:
                # Latest completed capture (not latest successful decode). Five
                # seconds of grace for independent archive/decoder processes.
                last=m.one(
                    "SELECT poll_uid FROM rakurs_modbus_poll_runs "
                    "FORCE INDEX (ix_modbus_poll_device_time) "
                    "WHERE device_id=2 AND observed_at_utc BETWEEN %s AND %s "
                    "AND LEFT(poll_uid,6)='v100p_' AND RIGHT(poll_uid,3)='_04' "
                    "ORDER BY observed_at_utc DESC,id DESC LIMIT 1",
                    (now-timedelta(seconds=120),now-timedelta(seconds=5)))
                cycle=last["poll_uid"] if last else None
            if not isinstance(cycle,str) or WIDE_REVIEW_UID.fullmatch(cycle) is None:
                return {"state":"PARTIAL","reason":"no_valid_completed_wide_cycle"}
            # An exact completed poll UID must belong to the commissioned
            # second inverter. Its persisted time anchors historical review.
            # Future or missing polls fail; no fallback to a different cycle.
            reference=now
            if archived:
                anchor=m.one(
                    "SELECT p.id,p.observed_at_utc,f.captured_at_utc "
                    "FROM rakurs_modbus_poll_runs p JOIN rakurs_modbus_frames f "
                    "ON f.poll_id=p.id AND f.device_id=p.device_id "
                    "WHERE p.poll_uid=%s AND p.device_id=2 AND p.slave_id=2 "
                    "AND p.status='complete' AND p.quality='good' "
                    "AND p.request_count=1 AND p.response_count=1 AND p.exception_count=0 "
                    "AND f.status='ok' AND f.function_code=3 AND f.start_address=210 "
                    "AND f.requested_count=8 LIMIT 2",(cycle,))
                if (not anchor or anchor["observed_at_utc"]>now
                        or anchor["captured_at_utc"]>now):
                    return {"state":"PARTIAL","reason":"archive_cycle_not_found_or_incomplete","cycle":cycle}
                reference=anchor["captured_at_utc"]
            check_budget()
            paired=load_paired_snapshot(m.rows,devices,reference,site_fields=True,batch_uid=cycle)
            check_budget()
            if paired.get("wire_verified") is not True:
                return {"state":"PARTIAL","reason":paired.get("state"),"cycle":cycle}
            frame_ids=paired["frame_ids"]
            bindings=m.rows(
                "SELECT b.*,f.field_key,f.unit AS field_unit,s.unit AS signal_unit,s.signal_key "
                "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                "WHERE b.enabled=1 AND b.device_id IN (1,2) AND d.kind='inverter' ORDER BY b.device_id,b.field_id LIMIT %s",
                (WIDE_REVIEW_MAX_BINDINGS+1,))
            if not bindings or len(bindings)>WIDE_REVIEW_MAX_BINDINGS:
                raise ValueError("Unexpected enabled profile size")
            projected={r["device_id"]:r["fields"] for r in paired["devices"]}
            items=[]; seen=set(); frames=[]
            for fid in frame_ids:
                check_budget()
                cur.execute(FRAME_SQL+"WHERE f.id=%s",(fid,))
                raw=cur.fetchone()
                if raw is None:
                    raise ValueError("Frame missing from consistent snapshot")
                frame=verified_frame(cur,raw)
                did=frame["device_id"]
                if frame["slave_id"]!=did:
                    raise ValueError("Frame unit identity mismatch")
                poll=m.one("SELECT status,quality,request_count,response_count,exception_count "
                           "FROM rakurs_modbus_poll_runs WHERE id=%s AND device_id=%s",
                           (frame["poll_id"],did))
                if (not poll or poll["status"]!="complete" or poll["quality"]!="good" or
                    poll["request_count"]!=1 or poll["response_count"]!=1 or poll["exception_count"]!=0):
                    raise ValueError("Incomplete archived poll")
                candidates=[b for b in bindings if b["device_id"]==did
                    and b["function_code"]==frame["function_code"]
                    and frame["start_address"]<=b["start_address"]
                    and b["start_address"]+binding_span(b)<=frame["start_address"]+len(frame["words"])]
                identity_addresses={int(k) for b in candidates for k in parse_json(b["identity_words_json"])}
                identity=identity_for(cur,frame,identity_addresses)
                check_budget()
                frames.append({"slot":did,"frame_id":fid,"poll_id":frame["poll_id"],
                    "start":frame["start_address"],"requested":frame["requested_count"],
                    "raw_words":len(frame["words"]),"at":frame["captured_at_utc"],
                    "words":frame["words"],"function_code":frame["function_code"],
                    "poll_status":poll["status"],"poll_quality":poll["quality"],
                    "identity_addresses_expected":len(identity_addresses),"identity_addresses_observed":len(identity)})
                # Single bounded query for exact timestamp (not latest values).
                stored_rows=m.rows(
                    "SELECT b.field_id,fs.observed_at_utc AS sample_stamp,fs.value_decimal AS sample_decimal,"
                    "fs.value_text AS sample_text,fs.raw_registers_json AS sample_words,"
                    "fs.quality AS sample_quality,fs.ingest_source AS sample_source,"
                    "e.frame_id AS evidence_frame_id,e.poll_id AS evidence_poll_id,"
                    "e.mapping_revision AS evidence_revision,e.signal_id AS evidence_signal_id,"
                    "ss.observed_at_utc AS signal_stamp,ss.value_decimal AS signal_decimal,"
                    "ss.quality AS signal_quality,ss.ingest_source AS signal_source "
                    "FROM rakurs_decoder_bindings b "
                    "LEFT JOIN rakurs_modbus_field_samples fs ON fs.device_id=b.device_id "
                    "AND fs.field_id=b.field_id AND fs.observed_at_utc=%s "
                    "LEFT JOIN rakurs_decoded_evidence e ON e.device_id=b.device_id "
                    "AND e.field_id=b.field_id AND e.observed_at_utc=%s "
                    "LEFT JOIN rakurs_samples ss ON ss.device_id=b.device_id "
                    "AND ss.signal_id=b.signal_id AND ss.observed_at_utc=%s "
                    "WHERE b.device_id=%s AND b.enabled=1 LIMIT %s",
                    (frame["captured_at_utc"],)*3+(did,WIDE_REVIEW_MAX_BINDINGS+1))
                stored={r["field_id"]:r for r in stored_rows}
                if len(stored)!=len(stored_rows) or len(stored)>WIDE_REVIEW_MAX_BINDINGS:
                    raise ValueError("Duplicate or excessive field evidence")
                for b in candidates:
                    check_budget()
                    key=(did,b["field_id"])
                    if key in seen:
                        raise ValueError("Ambiguous binding appears in two spans")
                    seen.add(key)
                    r=stored.get(b["field_id"],{})
                    try:
                        decoded=decode_binding(b,frame,identity)
                        state,reason=compare_wide_binding(b,frame,decoded,r)
                    except (DecodeError,ValueError,TypeError,KeyError,ArithmeticError):
                        decoded=None;state,reason="FAIL","invalid_decoder_or_storage_contract"
                    api=projected.get(did,{}).get(b["field_key"])
                    # Paired handler is deliberately a numeric subset of the
                    # full commissioned binding profile. Never claim HTTP/UI
                    # equality for fields that do not appear in this projection.
                    api_state="not_projected"
                    if api is not None:
                        api_state=("PASS" if decoded is not None and decoded["state"]=="good"
                            and api["value"]==decoded["value_decimal"] and api["frame_id"]==fid
                            and api["mapping_revision"]==decoded["mapping_revision"]
                            and api["observed_at_utc"]==frame["captured_at_utc"] else "FAIL")
                        if api_state=="FAIL":state,reason="FAIL","paired_projection_mismatch"
                    items.append({"slot":did,"field":b["field_key"],"signal":b["signal_key"],
                        "frame_id":fid,"at":frame["captured_at_utc"],"mapping_revision":decoded["mapping_revision"] if decoded else b["mapping_revision"],
                        "start_address":b["start_address"],"word_count":b["word_count"],
                        "unit":b["field_unit"],"signal_unit":b["signal_unit"],
                        "stored_quality":r.get("sample_quality"),"stored_source":r.get("sample_source"),
                        "raw_words":decoded["words"] if decoded else None,
                        "decoded":decoded["value_decimal"] if decoded else None,
                        "decoded_text":decoded["value_text"] if decoded else None,
                        "stored":r.get("sample_decimal"),"stored_text":r.get("sample_text"),
                        "dashboard_stored":r.get("signal_decimal"),"paired_projection":api.get("value") if api else None,
                        "projection_state":api_state,"state":state,"reason":reason})
            outside=[{"slot":b["device_id"],"field":b["field_key"]}
                     for b in bindings if (b["device_id"],b["field_id"]) not in seen]
            counts=Counter(i["state"] for i in items)
            per_slot={str(slot):dict(Counter(i["state"] for i in items if i["slot"]==slot)) for slot in (1,2)}
            core=coherent_core(paired)
            state=("FAIL" if counts["FAIL"] else "PARTIAL" if counts["PARTIAL"] or
                   not core or not items else "PASS")
            check_budget()
            return {"state":state,"scope":"exact_completed_wide_cycle_enabled_bindings",
                    "review_mode":"archive" if archived else "recent",
                    "mapping_scope":"current_enabled_bindings","live_freshness_claimed":not archived,
                    "checked_at":now,"reference_at":reference,
                    "cycle":cycle,"first_at":paired["first_at"],"last_at":paired["at"],
                    "span_seconds":paired["span_seconds"],"frames":frames,"counts":dict(counts),
                    "per_slot":per_slot,"profile_enabled":len(bindings),"covered_bindings":len(seen),
                    "outside_cycle":outside,"core_available":core is not None,
                    "projection_counts":dict(Counter(i["projection_state"] for i in items)),
                    "fields":items,"all_catalog_verified":False,"physical_verified":False,
                    "http_ui_verified":False,"elapsed_ms":round((monotonic()-begin)*1000,2)}
        finally:
            try:
                db.rollback()
            finally:
                cur.execute("SET SESSION MAX_EXECUTION_TIME=%s",(old_limit,))

