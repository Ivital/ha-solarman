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
