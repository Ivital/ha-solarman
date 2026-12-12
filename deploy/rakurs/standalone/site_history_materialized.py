"""Bounded persisted V2 history payloads using the existing derived day row.

The compressed field is an optional, versioned extension to the V2 day
snapshot. No raw data or SQL schema changes. Exact clipped request edges
are always recomputed; the materialized interior is a dated estimate.
"""
import base64
import hashlib
import json
import zlib
from datetime import timedelta
from decimal import Decimal as D

from .energy_period_rollup import utc_value
from .energy_integral_audit import seconds

SCHEMA = "rakurs-site-buckets-v2-1"
SCOPES = ("native_branch_sum", "master_external_ct")
CHANNELS = ("pv", "load", "battery", "grid", "generator")
STEP = timedelta(minutes=5)
# One local day can be 25 hours at the autumn DST transition.
MAX_PLAIN = 2 * 1024 * 1024
MAX_ENCODED = 240 * 1024
MAX_AGE = timedelta(minutes=35)
BRACKET = timedelta(seconds=120)
TOL = D("0.000000001")


class PayloadTooLarge(ValueError):
    """Optional materialization may be omitted without losing daily totals."""


def number(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("Expected finite decimal")
    v = D(str(value))
    if not v.is_finite():
        raise ValueError("Nonfinite history value")
    return v


def optional(value):
    return None if value is None else number(value)


def encode(report):
    raw = json.dumps({k: report["scenarios"][k]["buckets"] for k in SCOPES},
                     default=str, sort_keys=True, separators=(",", ":"),
                     allow_nan=False).encode()
    if len(raw) > MAX_PLAIN:
        raise PayloadTooLarge("Oversized V2 daily history")
    payload = base64.b64encode(zlib.compress(raw, 6)).decode("ascii")
    if len(payload) > MAX_ENCODED:
        raise PayloadTooLarge("Oversized compressed V2 daily history")
    return {"schema": SCHEMA, "sha256": hashlib.sha256(raw).hexdigest(),
            "payload": payload}


def decode(row):
    obj = row.get("history_buckets")
    if not isinstance(obj, dict) or obj.get("schema") != SCHEMA:
        raise ValueError("Unsupported history payload")
    payload = obj["payload"]
    if not isinstance(payload, str) or len(payload) > MAX_ENCODED:
        raise ValueError("History payload limit")
    try:
        inflater = zlib.decompressobj()
        raw = inflater.decompress(base64.b64decode(payload, validate=True), MAX_PLAIN + 1)
    except (ValueError, zlib.error) as exc:
        raise ValueError("Invalid compressed history") from exc
    if (len(raw) > MAX_PLAIN or not inflater.eof or inflater.unused_data
            or inflater.unconsumed_tail or hashlib.sha256(raw).hexdigest() != obj.get("sha256")):
        raise ValueError("History payload integrity failure")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != set(SCOPES):
        raise ValueError("Invalid history scopes")
    lo, hi = utc_value(row["first"]), utc_value(row["last"])
    result = {}
    for scope in SCOPES:
        src = data[scope]
        if not isinstance(src, list) or not 1 <= len(src) <= 301:
            raise ValueError("History bucket count")
        cursor = lo
        restored = []
        for b in src:
            start, end = utc_value(b["start"]), utc_value(b["end"])
            edge = cursor.replace(minute=cursor.minute // 5 * 5, second=0, microsecond=0) + STEP
            if start != cursor or end != min(edge, hi) or end <= start:
                raise ValueError("History axis mismatch")
            duration = number(b["expected_seconds"])
            support = number(b["covered_seconds"])
            state = "full" if support == duration else "partial" if support else "missing"
            if duration != seconds(end - start) or not 0 <= support <= duration or b["state"] != state:
                raise ValueError("Invalid history support")
            if set(b["channels"]) != set(CHANNELS):
                raise ValueError("Invalid history channels")
            channels = {}
            for ch, c in b["channels"].items():
                fields = ("positive_kwh", "negative_kwh", "mean_kw", "covered_min_kw", "covered_max_kw")
                if set(c) != set(fields):
                    raise ValueError("Invalid history quantity")
                v = {k: optional(c[k]) for k in fields}
                pos, neg, mean, minimum, maximum = (v[k] for k in fields)
                if support:
                    if any(x is None for x in (pos, neg, minimum, maximum)) or min(pos, neg) < 0 or minimum > maximum:
                        raise ValueError("Invalid history magnitude")
                    if ch in ("pv", "load") and (neg != 0 or minimum < 0):
                        raise ValueError("Unexpected reverse PV/load")
                    if (mean is None) != (state != "full"):
                        raise ValueError("Invalid mean coverage")
                    if mean is not None and abs(mean - (pos-neg)*3600/duration) > TOL:
                        raise ValueError("Invalid history mean")
                elif any(x is not None for x in v.values()):
                    raise ValueError("Missing history must remain null")
                channels[ch] = v
            incoming, outgoing, residual = (optional(b[k]) for k in ("incoming_kwh", "outgoing_kwh", "residual_kwh"))
            if support:
                expected_in = sum((channels[ch]["positive_kwh"] for ch in ("pv","grid","battery","generator")), D(0))
                expected_out = channels["load"]["positive_kwh"] + sum((channels[ch]["negative_kwh"] for ch in ("grid","battery","generator")), D(0))
                if any(x is None for x in (incoming,outgoing,residual)) or any(abs(x-y)>TOL for x,y in ((incoming,expected_in),(outgoing,expected_out),(residual,incoming-outgoing))):
                    raise ValueError("History balance mismatch")
            elif any(x is not None for x in (incoming,outgoing,residual)):
                raise ValueError("Missing balance must remain null")
            restored.append({"start":start,"end":end,"state":state,"covered_seconds":support,
                             "expected_seconds":duration,"channels":channels,"incoming_kwh":incoming,
                             "outgoing_kwh":outgoing,"residual_kwh":residual})
            cursor=end
        if cursor != hi:
            raise ValueError("Incomplete daily axis")
        summary = summarize(scope, restored, lo, hi)
        expected = row["scenarios"][scope]
        for key in ("state","grid_source"):
            if summary[key] != expected[key]:
                raise ValueError("Daily history summary mismatch")
        for key in ("covered_seconds","excluded_seconds","coverage_pct","incoming_kwh","outgoing_kwh","residual_kwh"):
            if optional(summary[key]) != optional(expected[key]):
                raise ValueError("Daily history summary mismatch")
        if summary["totals"] is None:
            if expected["totals"] is not None:
                raise ValueError("Daily history totals mismatch")
        elif any(summary["totals"][ch][k] != number(expected["totals"][ch][k])
                 for ch in CHANNELS for k in ("positive_kwh","negative_kwh")):
            raise ValueError("Daily history totals mismatch")
        result[scope] = restored
    return result


def summarize(scope, rows, lo, hi):
    """Keep the exact Decimal summation order of the raw V2 report."""
    covered = incoming = outgoing = D(0)
    totals = {ch:{"positive_kwh":D(0),"negative_kwh":D(0)} for ch in CHANNELS}
    cursor = lo
    for b in rows:
        if b["start"] != cursor or not cursor < b["end"] <= hi:
            raise ValueError("Discontinuous V2 assembly")
        cursor = b["end"]
        support = b["covered_seconds"]
        covered += support
        if support:
            for ch in CHANNELS:
                for k in totals[ch]:
                    totals[ch][k] += b["channels"][ch][k]
            incoming += b["incoming_kwh"]
            outgoing += b["outgoing_kwh"]
    if cursor != hi:
        raise ValueError("Incomplete V2 assembly")
    elapsed = seconds(hi-lo)
    return {"state":"estimated" if covered else "unavailable","grid_source":scope,
            "covered_seconds":covered,"excluded_seconds":elapsed-covered,
            "coverage_pct":100*covered/elapsed,"buckets":rows,
            "totals":totals if covered else None,"incoming_kwh":incoming if covered else None,
            "outgoing_kwh":outgoing if covered else None,
            "residual_kwh":incoming-outgoing if covered else None}


def materialized(rows, lo, hi, cutoff, *, decoded_history=None):
    """Only whole UTC5 intervals, past both the evidence bracket and age limit.

    Recorded replay invalidation and current mapping are checked by the
    existing MySQL daily-row reader before this function is called. Ordinary
    late decoding may still alter estimates; each cached bucket carries the
    actual snapshot cutoff. Never advertise it as a fresh raw reading.
    """
    found = {}
    for row in rows:
        snapshot = utc_value(row["source_cutoff_utc"])
        if not cutoff - MAX_AGE <= snapshot <= cutoff or not row.get("history_buckets"):
            continue
        data = (decoded_history or {}).get(row["date"])
        if data is None:data=decode(row)
        for i, b in enumerate(data[SCOPES[0]]):
            start, end = b["start"], b["end"]
            if not (lo <= start < end <= hi and end-start == STEP and start.minute%5 == 0
                    and not start.second and not start.microsecond and end <= snapshot-BRACKET):
                continue
            if start in found:
                raise ValueError("Duplicate materialized bucket")
            pair = {scope:data[scope][i] for scope in SCOPES}
            if any(v["start"]!=start or v["end"]!=end for v in pair.values()):
                raise ValueError("Materialized axis mismatch")
            found[start] = (pair, snapshot)
    return found


def partition(bounds, cached):
    """Group uncached adjacent intervals; exact partial edges never reuse data."""
    parts = []
    for lo,hi in bounds:
        item = cached.get(lo)
        if item is not None and item[0][SCOPES[0]]["end"]==hi:
            parts.append((lo,hi,item))
        elif parts and parts[-1][2] is None and parts[-1][1] == lo:
            parts[-1] = (parts[-1][0],hi,None)
        else:
            parts.append((lo,hi,None))
    return parts
