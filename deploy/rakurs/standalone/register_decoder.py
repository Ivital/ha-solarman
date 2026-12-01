"""V64 offline register decoder for explicit candidate profiles.

No network, no database, no commissioning or live signal authorization.
Wire validity and register semantics are independent requirements.
"""
from dataclasses import dataclass
from decimal import Decimal
from .modbus_archive import normalize


@dataclass(frozen=True)
class Field:
    key: str
    unit: str
    addresses: tuple[int, ...]  # explicit most-significant-word first
    scale: Decimal = Decimal("1")
    offset: Decimal = Decimal("0")  # physical = raw * scale + offset
    signed: bool = False
    invalid_words: tuple[tuple[int, ...], ...] = ()
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    function_code: int = 3

    def __post_init__(self):
        if (not self.key or not self.unit or self.function_code not in (3, 4)
                or len(self.addresses) not in (1, 2, 4)
                or len(set(self.addresses)) != len(self.addresses)
                or any(type(a) is not int or not 0 <= a <= 65535 for a in self.addresses)):
            raise ValueError("Invalid field identity or register layout")
        if type(self.signed) is not bool:
            raise ValueError("Explicit signedness required")
        if (not isinstance(self.scale, Decimal) or not self.scale.is_finite()
                or self.scale == 0 or not isinstance(self.offset, Decimal)
                or not self.offset.is_finite()):
            raise ValueError("Invalid conversion")
        for bound in (self.minimum, self.maximum):
            if bound is not None and (not isinstance(bound, Decimal) or not bound.is_finite()):
                raise ValueError("Invalid physical range")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("Inverted physical range")
        if any(len(words) != len(self.addresses) or any(
                type(w) is not int or not 0 <= w <= 65535 for w in words)
                for words in self.invalid_words):
            raise ValueError("Invalid sentinel words")

    def decode(self, words):
        if len(words) != len(self.addresses) or any(
                type(w) is not int or not 0 <= w <= 65535 for w in words):
            raise ValueError("Invalid raw words")
        words = tuple(words)
        if words in self.invalid_words:
            return None, "sentinel"
        raw = 0
        for word in words:
            raw = (raw << 16) | word
        bits = 16 * len(words)
        if self.signed and raw & (1 << (bits - 1)):
            raw -= 1 << bits
        value = Decimal(raw) * self.scale + self.offset
        if ((self.minimum is not None and value < self.minimum)
                or (self.maximum is not None and value > self.maximum)):
            return None, "out_of_range"
        return value, "candidate"


# Narrow, deliberately UNVERIFIED subset of the repository's deye_p3.yaml.
# FC03 is a candidate assumption; SG05LP3 firmware and FC require hardware
# validation. Model-dependent scales, power polarity, multi-sensor expressions,
# writes, and BMS-specific addresses are deliberately excluded here.
def candidate_fields():
    f = []
    for i in range(1, 5):
        addr = 0x02A4 + (i - 1) * 2
        f.extend((
            Field(f"pv{i}_voltage", "V", (addr,), Decimal(".1")),
            Field(f"pv{i}_current", "A", (addr + 1,), Decimal(".1")),
        ))
    for prefix, start in (("output", 0x0273), ("load", 0x0284)):
        for i in range(1, 4):
            f.append(Field(f"{prefix}_l{i}_voltage", "V",
                           (start + i - 1,), Decimal(".1")))
    for i in range(1, 4):
        f.append(Field(f"output_l{i}_current", "A",
                       (0x0276 + i - 1,), Decimal(".01"), signed=True))
    f.extend((
        Field("battery_soc", "%", (0x024C,), minimum=Decimal(0), maximum=Decimal(100)),
        Field("grid_frequency", "Hz", (0x0261,), Decimal(".01")),
        Field("output_frequency", "Hz", (0x027E,), Decimal(".01")),
        Field("load_frequency", "Hz", (0x028F,), Decimal(".01")),
    ))
    # V105.3 (2024-07-10), pp. 37–38: each total is explicitly
    # low word followed by high word, 0.1 kWh. Reverse address order
    # for the decoder's explicit MSW-first representation.
    for key, daily, low in (
        ("battery_charge", 514, 516),
        ("battery_discharge", 515, 518),
        ("grid_import", 520, 522),
        ("grid_export", 521, 524),
        ("load_energy", 526, 527),
    ):
        f.extend((
            Field(key + "_day", "kWh", (daily,), Decimal(".1")),
            Field(key + "_total", "kWh", (low + 1, low), Decimal(".1")),
        ))
    # V105.3 pp. 41–43: battery 1 signed current, three grid
    # phase voltages and six explicitly signed CT currents.
    f.append(Field("battery1_current", "A", (591,), Decimal(".01"), signed=True))
    for i in range(1, 4):
        f.extend((
            Field(f"grid_l{i}_voltage", "V", (597 + i,), Decimal(".1")),
            Field(f"internal_ct{i}_current", "A", (609 + i,), Decimal(".01"), signed=True),
            Field(f"external_ct{i}_current", "A", (612 + i,), Decimal(".01"), signed=True),
        ))
    # PV lifetime 534/535 is marked reserved in the supplied document.
    # Do not treat it as a validated production counter.
    return tuple(f)


def decode_candidate(payload, fields=None):
    """Decode candidate values only from successful, wire-checked raw frames.

    Never stitch words across requests; conflicts invalidate the entire field.
    No result is suitable for dashboard ingestion or physical commissioning.
    """
    item = normalize(payload)
    if item["quality"] == "simulated":
        raise ValueError("Wire-verified raw input required")
    fields = candidate_fields() if fields is None else tuple(fields)
    if not all(isinstance(f, Field) for f in fields):
        raise ValueError("Explicit field definitions required")
    if len({f.key for f in fields}) != len(fields):
        raise ValueError("Duplicate field keys")
    result = []
    for f in fields:
        matches = []
        observations = {a: set() for a in f.addresses}
        for frame in item["frames"]:
            if frame["status"] != "ok" or frame["function_code"] != f.function_code:
                continue
            start = frame["start_address"]
            words = frame["words"]
            for a in f.addresses:
                if start <= a < start + len(words):
                    observations[a].add(words[a - start])
            if all(start <= a < start + len(words) for a in f.addresses):
                matches.append((tuple(words[a - start] for a in f.addresses), frame))
        row = {"field_key": f.key, "unit": f.unit, "addresses": list(f.addresses),
               "function_code": f.function_code, "value_decimal": None,
               "state": "missing", "sequence_no": None, "captured_at_utc": None}
        if any(len(v) > 1 for v in observations.values()):
            row["state"] = "conflicting"
        elif matches:
            words, frame = matches[0]
            value, state = f.decode(words)
            row.update(value_decimal=value, state=state,
                       sequence_no=frame["sequence_no"],
                       captured_at_utc=frame["captured"].isoformat() + "Z",
                       raw_words=list(words))
        elif any(observations.values()):
            row["state"] = "incomplete_frame"
        result.append(row)
    return {"device_key": item["device_key"], "poll_uid": item["poll_uid"],
            "slave_id": item["slave_id"], "profile": "deye_p3_v1053_candidate_subset",
            "profile_verified": False, "live_ingest_allowed": False,
            "fields": result}


def plan_candidate_reads(fields=None, *, maximum_words=8):
    """Offline FC03/04 plan, never requests gaps outside declared fields.

    A multiword field must fit entirely in one planned request. Overlap
    between requests is allowed when necessary to keep every field intact.
    This is a candidate plan, not an authorized hardware operation.
    """
    if type(maximum_words) is not int or not 1 <= maximum_words <= 125:
        raise ValueError("Invalid read limit")
    fields = candidate_fields() if fields is None else tuple(fields)
    if not all(isinstance(f, Field) for f in fields):
        raise ValueError("Explicit field definitions required")
    if len({f.key for f in fields}) != len(fields):
        raise ValueError("Duplicate field keys")
    result = []
    for fc in (3, 4):
        relevant = [f for f in fields if f.function_code == fc]
        known = {a for f in relevant for a in f.addresses}
        ranges = sorted((min(f.addresses), max(f.addresses), f.key)
                        for f in relevant)
        groups = []
        for start, end, key in ranges:
            if end - start + 1 > maximum_words:
                raise ValueError("Field exceeds request limit: " + key)
            if any(a not in known for a in range(start, end + 1)):
                raise ValueError("Field spans undeclared registers: " + key)
            if (groups and start <= groups[-1][1] + 1
                    and max(end, groups[-1][1]) - groups[-1][0] + 1 <= maximum_words):
                lo, hi, keys = groups[-1]
                groups[-1] = (lo, max(end, hi), keys + [key])
            else:
                groups.append((start, end, [key]))
        for start, end, keys in groups:
            result.append({"function_code": fc, "start_address": start,
                           "register_count": end - start + 1,
                           "field_keys": keys})
    return {"profile_verified": False, "live_ingest_allowed": False,
            "requests": result}


def assemble_candidate_cycle(polls, *, fields=None, maximum_span_seconds=60):
    """Validate and assemble independently captured read groups, offline only.

    Preserve original raw payloads. Never merge different devices, slaves,
    transports or sources. A missing group is not a zero or a successful read.
    """
    from copy import deepcopy
    if type(maximum_span_seconds) is not int or not 1 <= maximum_span_seconds <= 300:
        raise ValueError("Invalid candidate cycle time window")
    fields = candidate_fields() if fields is None else tuple(fields)
    plan = plan_candidate_reads(fields)["requests"]
    expected = {(r["function_code"], r["start_address"], r["register_count"])
                for r in plan}
    polls = list(polls)
    if not polls or len(polls) > len(plan):
        raise ValueError("Invalid candidate cycle group count")
    records = []
    identity = None
    received = set()
    uids = set()
    for payload in polls:
        item = normalize(payload)
        if item["quality"] == "simulated" or len(item["frames"]) != 1:
            raise ValueError("Expected one wire-verified capture per group")
        frame = item["frames"][0]
        key = (frame["function_code"], frame["start_address"], frame["requested_count"])
        if key not in expected or key in received or item["poll_uid"] in uids:
            raise ValueError("Unexpected or repeated capture group")
        current = (item["device_key"], item["slave_id"], item["transport"],
                   payload.get("wire_format"), item["source"])
        if identity is not None and current != identity:
            raise ValueError("Mixed capture identity")
        identity = current
        received.add(key)
        uids.add(item["poll_uid"])
        records.append((item, frame, deepcopy(payload)))
    times = [t for item, frame, _ in records for t in (item["observed"], frame["captured"])]
    start, end = min(times), max(times)
    if (end - start).total_seconds() > maximum_span_seconds:
        raise ValueError("Candidate cycle exceeds time window")
    # A derived payload is used only for re-verification and decoding.
    # Original captures, their poll UIDs and their wire bytes remain separate.
    first = records[0][2]
    combined = {k: first.get(k) for k in (
        "device_key", "poll_uid", "transport", "wire_format", "slave_id", "ingest_source")}
    combined["observed_at_utc"] = start.isoformat() + "Z"
    complete = received == expected and all(
        frame["status"] == "ok" and item["quality"] == "good"
        for item, frame, _ in records)
    combined["quality"] = "good" if complete else "partial"
    combined["frames"] = []
    for sequence, (_, frame, original) in enumerate(records, 1):
        raw = original["frames"][0]
        raw_frame = dict(raw, sequence_no=sequence,
                         captured_at_utc=frame["captured"].isoformat() + "Z")
        combined["frames"].append(raw_frame)
    decoded = decode_candidate(combined, fields)
    return {"state": "complete_capture" if complete else "partial_capture",
            "profile_verified": False, "live_ingest_allowed": False,
            "expected_groups": len(expected), "received_groups": len(received),
            "missing_groups": sorted(expected - received),
            "duration_seconds": (end - start).total_seconds(),
            "captures": [original for _, _, original in records],
            "candidate_values": decoded["fields"]}


def split_power_reference_fields():
    """V105.3 pp. 42–50: signed 32-bit powers with distant high words.

    Reference only. These cannot be read atomically by the current 8-word
    probe, and are deliberately NOT in candidate_fields(). The offline
    decoder still requires both words in one verified response.
    """
    fields = []
    for name, low, high in (
        ("grid_internal", 604, 700),
        ("grid_external", 616, 705),
        ("output", 633, 691),
        ("load", 650, 656),
    ):
        for index, phase in enumerate(("l1", "l2", "l3", "total")):
            fields.append(Field(f"{name}_{phase}_power", "W",
                                (high + index, low + index), signed=True))
    return tuple(fields)


def lv_reference_fields():
    """V105.3 pp. 41, 47: explicit L (low voltage) scales only.

    The document's battery-output-power note is ambiguous (H twice);
    omit it. Do not treat the L variant as firmware-verified.
    """
    return (
        Field("battery1_voltage", "V", (587,), Decimal(".01")),
        Field("battery2_voltage", "V", (593,), Decimal(".01")),
        *(Field(f"pv{i}_power", "W", (671 + i,)) for i in range(1, 5)),
    )


def battery_pack_reference_fields():
    """V105.3 pp. 54–57 battery Pack protocol, not inverter FC map.

    Separate reference profile. Exclude unclear signed current,
    temperature encoding, serial packing, reserve registers and
    model-dependent Pack count. Never append these to an inverter plan.
    """
    percent = dict(minimum=Decimal(0), maximum=Decimal(100))
    return (
        Field("pack_count", "count", (10002,)),
        Field("pack_voltage", "V", (10003,), Decimal(".1")),
        Field("pack_soc", "%", (10005,), **percent),
        Field("pack_soh", "%", (10006,), **percent),
        Field("pack_remaining_capacity", "Ah", (10007,)),
        Field("pack_charge_voltage", "V", (10009,), Decimal(".1")),
        Field("pack_discharge_voltage", "V", (10010,), Decimal(".1")),
        Field("pack_charge_end_voltage", "V", (10011,)),
        Field("pack_discharge_end_voltage", "V", (10012,)),
        Field("pack_charge_limit_current", "A", (10013,)),
        Field("pack_discharge_limit_current", "A", (10014,)),
        Field("pack_offgrid_charge_limit_current", "A", (10015,)),
        Field("pack_offgrid_discharge_limit_current", "A", (10016,)),
        Field("module1_voltage", "V", (10040,), Decimal(".01")),
        Field("module1_soc", "%", (10047,), Decimal(".1"), **percent),
        Field("module1_soh", "%", (10048,), Decimal(".1"), **percent),
        Field("module1_remaining_capacity", "Ah", (10049,), Decimal(".1")),
        Field("module1_total_capacity", "Ah", (10050,), Decimal(".1")),
        Field("module1_charge_voltage", "V", (10051,), Decimal(".01")),
        Field("module1_max_cell_voltage", "V", (10054,), Decimal(".01")),
        Field("module1_min_cell_voltage", "V", (10055,), Decimal(".01")),
        Field("module1_cycle_count", "count", (10056,)),
    )


def candidate_cycle_review(polls):
    """Create a reproducible evidence package for one archived V64 cycle.

    This is deliberately not an authorization or a database write plan.
    Every candidate value links to its individual raw capture and exact
    decoder definition. A partial cycle cannot pass the review gate.
    """
    import re
    from .modbus_archive import payload_fingerprint
    fields = candidate_fields()
    plan = plan_candidate_reads(fields)["requests"]
    entries = []
    cycle_id = None
    for payload in polls:
        item = normalize(payload)
        match = re.fullmatch(r"(v64g_[0-9a-f]{32})_([0-9]{2})", item["poll_uid"])
        if (not match or item["source"] != "rakurs_poll_worker"
                or item["transport"] not in ("modbus-tcp", "gateway")
                or item["quality"] not in ("good", "partial")
                or len(item["frames"]) != 1):
            raise ValueError("Expected archived V64 worker capture")
        if cycle_id is not None and cycle_id != match[1]:
            raise ValueError("Mixed capture cycles")
        cycle_id = match[1]
        ordinal = int(match[2])
        if not 1 <= ordinal <= len(plan):
            raise ValueError("Invalid cycle ordinal")
        group = plan[ordinal - 1]
        frame = item["frames"][0]
        if (frame["function_code"], frame["start_address"], frame["requested_count"]) != (
                group["function_code"], group["start_address"], group["register_count"]):
            raise ValueError("Unexpected ordinal register group")
        entries.append((ordinal, payload, item, payload_fingerprint(item)))
    if not entries:
        raise ValueError("Empty capture review")
    entries.sort(key=lambda row: row[0])
    cycle = assemble_candidate_cycle([row[1] for row in entries], fields=fields)
    definitions = {field.key: field for field in fields}
    values = []
    for row in cycle["candidate_values"]:
        field = definitions[row["field_key"]]
        evidence = dict(row, scale=str(field.scale), offset=str(field.offset),
                        signed=field.signed, source_poll_uid=None,
                        source_payload_sha256=None, source_frame_sequence=None,
                        source_cycle_ordinal=None)
        seq = row["sequence_no"]
        if seq is not None:
            ordinal, _, item, fingerprint = entries[seq - 1]
            evidence.update(source_poll_uid=item["poll_uid"],
                            source_payload_sha256=fingerprint,
                            source_frame_sequence=item["frames"][0]["sequence_no"],
                            source_cycle_ordinal=ordinal)
        values.append(evidence)
    return {"cycle_id": cycle_id, "device_key": entries[0][2]["device_key"],
            "slave_id": entries[0][2]["slave_id"], "profile": "v64_candidate",
            "capture_state": cycle["state"], "expected_groups": len(plan),
            "received_groups": cycle["received_groups"],
            "duration_seconds": cycle["duration_seconds"],
            "missing_groups": cycle["missing_groups"],
            "candidate_count": sum(v["state"] == "candidate" for v in values),
            "fields": values, "profile_verified": False,
            "live_ingest_allowed": False, "database_writes": 0}
