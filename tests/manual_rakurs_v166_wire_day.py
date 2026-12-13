"""V166 engineering export. stdout is CSV, stderr is a compact audit log.

Replay retained wide power replies. Only the separate #195 anchor uses the
full raw-register and identity replay. No HTTP, device access or database writes.
"""
from collections import Counter, defaultdict
import csv
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import json
import re
import struct
import sys
from zoneinfo import ZoneInfo

from standalone.common_load_profile import GRID_ADDRESSES, GRID_FIELDS, GRID_GAP, voltage_state
from standalone.modbus_wire import verify_read
from standalone.paired_snapshot import MAX_PAIR_SKEW, SOURCE, physical_pair, wide_cycle_report
from standalone.site_measurement import GROUPS
from standalone.verified_decode import binding_offsets, decode_words, parse_json, rule_revision

DAY = date(2026, 12, 12)
ANCHOR = "v100p_4d61d89161ff301e596e5d9e6a280731_04"
# Confirmed installed inputs in the V173 MPPT acceptance, not inferred from zeros.
INSTALLED = {1: 2, 2: 1}
TOTALS = {"grid": "p3_0184", "ct": "p3_0179", "pv": "p3_0220"}


def emit(label, **data):
    print(label, json.dumps(data, default=str, ensure_ascii=False), file=sys.stderr, flush=True)


def bounds(day):
    def midnight(d):
        local = datetime.combine(d, time.min, ZoneInfo("Europe/Kyiv"))
        return local.astimezone(timezone.utc).replace(tzinfo=None)
    return midnight(day), midnight(day + timedelta(days=1))


def check_anchor(report):
    if report.get("cycle") != ANCHOR or report.get("review_mode") != "archive":
        raise ValueError("anchor unavailable")
    fields = {(f["slot"], f["field"]): f for f in report["fields"]}
    if len(fields) != len(report["fields"]):
        raise ValueError("duplicate archived field")

    def watts(slot, number):
        f = fields[slot, f"p3_{number:04d}"]
        if (f["state"] != "PASS" or f["projection_state"] != "PASS" or f["unit"] != "W"
                or f["decoded"] != f["stored"] or f["decoded"] != f["paired_projection"]):
            raise ValueError("archive field mismatch")
        return f["decoded"]

    grid = [watts(s, 184) for s in (1, 2)]
    ct = [watts(1, n) for n in range(176, 180)]
    office = [watts(1, n) + watts(2, n) for n in range(208, 212)]
    if grid != [1773, 1321] or ct != [751, 143, 879, 1773] or office != [1731, 350, 3619, 5700]:
        raise ValueError("different values from #195")
    return dict(grid_w=grid, master_ct_w=ct, office_w=office, checked_fields=14,
                frames=[fields[s, "p3_0184"]["frame_id"] for s in (1, 2)])


def layout(slot):
    # key -> addresses, unit, signed, scale
    expected = {k: ((a,), GRID_FIELDS[k], False, ".01" if a == 609 else ".1")
                for k, a in GRID_ADDRESSES.items()}
    groups = ["grid", "internal_ct"]
    if slot == 1:
        groups.append("external_ct")
        for n in range(3):
            expected[f"p3_{173+n:04d}"] = ((613+n,), "A", True, ".01")
    for name in groups:
        phases, total, low, high = GROUPS[name]
        for key, a, b in zip((*phases, total), low, high, strict=True):
            expected[key] = ((a, b), "W", True, "1")
    expected["p3_0220"] = ((672, 673, 674, 675), "W", False, "1")
    return expected


def profile(query, device):
    slot = device["id"]
    expected = layout(slot)
    rows = query(
        "SELECT b.field_id,b.signal_id,b.start_address,b.word_count,b.mapping_revision,"
        "b.rule_json,b.identity_words_json,k.field_key,k.unit "
        "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields k ON k.id=b.field_id "
        "WHERE b.device_id=%s AND b.serial_number=%s AND b.enabled=1 AND b.function_code=3 "
        "AND k.field_key IN (" + ",".join(["%s"] * len(expected)) + ")",
        (slot, device["serial_number"], *expected))
    bindings = {b["field_key"]: b for b in rows}
    if len(rows) != len(bindings) or not set(totals(slot).values()) <= bindings.keys():
        raise ValueError(f"slot {slot} missing/ambiguous bindings {sorted(expected.keys()-bindings.keys())}")
    for key, b in bindings.items():
        addresses, unit, signed, scale = expected[key]
        rule = parse_json(b["rule_json"])
        revision = rule_revision(rule, parse_json(b["identity_words_json"]), device["serial_number"],
                                 3, b["start_address"], b["word_count"])
        offsets = tuple(b["start_address"] + i for i in binding_offsets(b))
        if (offsets != addresses or b["unit"] != unit or revision != b["mapping_revision"]
                or rule.get("signed") is not signed or Decimal(str(rule["scale"])) != Decimal(scale)
                or Decimal(str(rule.get("offset", 0))) != 0
                or rule["mode"] != ("sum_words" if key == "p3_0220" else "numeric")
                or (len(addresses) == 2 and rule.get("word_order") != [1, 0])):
            raise ValueError(f"slot {slot} mapping changed {key}")
        b.update(indices=[a - 584 for a in addresses], rule=rule)
    missing = expected.keys() - bindings.keys()
    if missing:
        emit("MISSING_BINDINGS", slot=slot, fields=sorted(missing))
    return bindings


def totals(slot):
    return {k: v for k, v in TOTALS.items() if slot == 1 or k != "ct"}


def frames(query, slot, bindings, lo, hi):
    # Drive each bounded read by capture time, never by latest sample or poll creation time.
    columns, joins, params = [], [], []
    for name, key in totals(slot).items():
        b = bindings[key]
        columns.append(f"s_{name}.value_decimal AS db_{name}")
        joins.append(f"""
          LEFT JOIN rakurs_decoded_evidence e_{name} FORCE INDEX (PRIMARY)
            ON e_{name}.device_id=f.device_id AND e_{name}.field_id=%s
            AND e_{name}.observed_at_utc=f.captured_at_utc AND e_{name}.frame_id=f.id
            AND e_{name}.poll_id=p.id AND e_{name}.mapping_revision=%s AND e_{name}.signal_id <=> %s
          LEFT JOIN rakurs_modbus_field_samples s_{name} FORCE INDEX (PRIMARY)
            ON s_{name}.device_id=e_{name}.device_id AND s_{name}.field_id=e_{name}.field_id
            AND s_{name}.observed_at_utc=f.captured_at_utc AND s_{name}.quality='good'
            AND s_{name}.ingest_source='rakurs_verified_decoder'""")
        params.extend((b["field_id"], b["mapping_revision"], b["signal_id"]))
    sql = f"""SELECT /*+ MAX_EXECUTION_TIME(1800) */ f.id AS frame_id,f.poll_id,f.device_id,
        f.captured_at_utc,f.function_code,f.start_address,f.requested_count,f.status,
        f.request_bytes,f.response_bytes,p.poll_uid,p.slave_id,p.transport,p.status AS poll_status,
        p.quality,p.ingest_source,p.request_count,p.response_count,p.exception_count,
        fp.poll_id AS fingerprint_id,{','.join(columns)}
        FROM rakurs_modbus_frames f FORCE INDEX (ix_modbus_frames_device_time)
        JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id
        LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id
        {''.join(joins)}
        WHERE f.device_id=%s AND f.captured_at_utc >= %s AND f.captured_at_utc < %s
        AND LEFT(p.poll_uid,6)='v100p_' AND (RIGHT(p.poll_uid,3) IN ('_01','_02') OR f.start_address=584)
        ORDER BY f.captured_at_utc,f.id LIMIT 1501"""
    while lo < hi:
        end = min(hi, lo + timedelta(hours=1))
        rows = query(sql, (*params, slot, lo, end))
        if len(rows) > 1500:
            raise ValueError("hourly frame bound exceeded")
        yield from rows
        lo = end


def verify(f, slot):
    if (not re.fullmatch(f"v100p_[0-9a-f]{{32}}_0{slot}", f["poll_uid"])
            or f["device_id"] != slot or f["slave_id"] != slot or f["fingerprint_id"] != f["poll_id"]
            or f["poll_status"] != "complete" or f["quality"] != "good" or f["ingest_source"] != SOURCE
            or (f["request_count"], f["response_count"], f["exception_count"]) != (1, 1, 0)
            or (f["function_code"], f["start_address"], f["requested_count"]) != (3, 584, 125)
            or f["status"] != "ok" or f["transport"] not in ("gateway", "modbus-tcp")):
        raise ValueError("invalid_metadata")
    rtu = f["transport"] == "gateway"
    response = bytes(f["response_bytes"] or b"")
    words = list(struct.unpack_from(">125H", response, 3 if rtu else 9))
    verify_read(transport=f["transport"], wire_format="rtu" if rtu else None, slave=slot,
                fc=3, address=584, count=125, status="ok", request=bytes(f["request_bytes"] or b""),
                response=response, words=words, bits=[])
    return words


def decode(words, bindings):
    values = {}
    for key, b in bindings.items():
        raw = [words[i] for i in b["indices"]]
        number, _, state = decode_words(raw, b["rule"])
        values[key] = number if state == "good" else None
        if state == "good" and len(raw) == 2:
            # Independent signed 32-bit reconstruction of the sparse pair.
            signed = struct.unpack(">i", struct.pack(">HH", raw[1], raw[0]))[0]
            if signed != number:
                raise ValueError("signed_word_order")
    return values


def phase_stats(stats, name, watts):
    l1, l2, l3, total = watts
    if None in watts:
        stats[name + "_invalid"] += 1
        return
    stats[name + "_l3_negative"] += int(l3 < 0)
    stats[name + "_l3_negative_l12_positive"] += int(l3 < 0 and l1 > 0 and l2 > 0)
    stats[name + "_l3_positive_l12_negative"] += int(l3 > 0 and l1 < 0 and l2 < 0)
    stats[name + "_phase_sum_differs"] += int(l1 + l2 + l3 != total)


def analyse(slot, f, words, values, counts, states):
    state = voltage_state({k: values[k] for k in GRID_FIELDS})
    stats = states[state]
    stats["frames"] += 1
    row = {"voltage_state": state}
    if None in values.values():
        counts["invalid_fields"] += 1
        row["invalid"] = "|".join(k for k, v in values.items() if v is None)
    for name, key in totals(slot).items():
        value = f["db_" + name]
        row["db_" + name] = value
        result = ("missing" if value is None else "invalid" if values[key] is None
                  else "match" if value == values[key] else "mismatch")
        counts[name + "_" + result] += 1
    pv = words[672-584:676-584]
    for n, value in enumerate(pv, 1):
        row[f"pv{n}_raw"] = value
        if value == 65535:
            counts[f"pv{n}_sentinel"] += 1
        elif n > INSTALLED[slot] and value:
            counts[f"pv{n}_outside_nonzero"] += 1
    if 65535 not in pv and values["p3_0220"] is not None:
        row["pv_minus_installed_w"] = values["p3_0220"] - sum(pv[:INSTALLED[slot]])
        if sum(pv) != values["p3_0220"]:
            counts["pv_sum_mismatch"] += 1

    def powers(group):
        phases, total, _, _ = GROUPS[group]
        return [values[k] for k in (*phases, total)]

    grid = powers("grid")
    phase_stats(stats, "grid", grid)
    phase_stats(stats, "internal", powers("internal_ct"))
    if slot == 1:
        ct = powers("external_ct")
        phase_stats(stats, "ct", ct)
        for key, a, b in zip(("l1", "l2", "l3", "total"), grid, ct, strict=True):
            if a is not None and b is not None:
                diff = a - b
                row[key + "_grid_minus_ct_w"] = diff
                stats[key + "_equal"] += int(diff == 0)
                peak = key + "_max_abs_w"
                stats[peak] = max(stats[peak], int(abs(diff)))
        for n in range(3):
            v, i = values[f"p3_{162+n:04d}"], values[f"p3_{173+n:04d}"]
            if None not in (v, i, ct[n]):
                # Apparent and active power are different. No power-factor or fault inference.
                row[f"l{n+1}_abs_ui_va"] = abs(v * i)
                if abs(ct[n]) > abs(v * i):
                    stats[f"l{n+1}_abs_p_gt_abs_ui"] += 1
    return row


def export_slot(writer, slot, bindings, stream, lo, hi):
    blanks = dict.fromkeys(layout(slot))
    prev, seen, counts, states = lo, set(), Counter(), defaultdict(Counter)
    valid = {}
    gaps = []

    def gap(end):
        if end - prev > GRID_GAP:
            gaps.append((prev, end))

    for f in stream:
        at, uid = f["captured_at_utc"], f["poll_uid"]
        if not lo <= at < hi or at < prev:
            raise ValueError("capture outside ordered range")
        counts["read"] += 1
        row = dict(slot=slot, captured_utc=at.isoformat(timespec="microseconds")+"Z",
                   poll_id=f["poll_id"], frame_id=f["frame_id"])
        try:
            words = verify(f, slot)
            if uid in seen or (valid and at == prev):
                raise ValueError("duplicate")
            seen.add(uid)
            values = blanks | decode(words, bindings)
        except (ValueError, struct.error) as exc:
            counts["rejected"] += 1
            row["invalid"] = "short_response" if isinstance(exc, struct.error) else str(exc)
            writer.writerow(row)
            continue
        gap(at)
        prev = at
        counts["wire"] += 1
        valid[uid[:-3]] = at
        row.update(poll_uid=uid, request_hex=f["request_bytes"].hex(), response_hex=f["response_bytes"].hex())
        row.update(values)
        row.update(analyse(slot, f, words, values, counts, states))
        writer.writerow(row)
    gap(hi)
    emit("WIRE_SLOT", slot=slot, counts=counts, gaps_gt_45s=len(gaps),
         longest_gap_s=max(((b-a).total_seconds() for a, b in gaps), default=0),
         first_gaps_utc=gaps[:3])
    for state, stats in sorted(states.items()):
        emit("PHASES", slot=slot, voltage=state, **stats)
    ok = bool(valid) and not gaps and not counts["rejected"] and not counts["invalid_fields"]
    ok = ok and all(counts[k+"_match"] == len(valid) for k in totals(slot))
    ok = ok and not any(k.endswith(("_sentinel", "_outside_nonzero", "_sum_mismatch")) for k in counts)
    return valid, ok


def compare_cycles(a, b):
    common = a.keys() & b.keys()
    skew = [(b[k]-a[k]).total_seconds() for k in common]
    return dict(only_1=len(a)-len(common), only_2=len(b)-len(common), common=len(common),
                out_of_order_or_late=sum(not 0 <= s <= MAX_PAIR_SKEW for s in skew),
                max_abs_s=max(map(abs, skew), default=None))


def export_day(m, output):
    lo, hi = bounds(DAY)
    db = m.conn()
    with db.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
    try:
        pair = physical_pair(m.parallel_registered_devices())
        if pair is None or m.one("SELECT UTC_TIMESTAMP(6) AS utc")["utc"] < hi:
            raise ValueError("commissioned pair and completed day required")
        columns = ["slot", "captured_utc", "poll_id", "frame_id", "poll_uid", "invalid", "voltage_state",
                   *sorted(layout(1)), "db_grid", "db_ct", "db_pv", "pv1_raw", "pv2_raw", "pv3_raw",
                   "pv4_raw", "pv_minus_installed_w", "l1_abs_ui_va", "l2_abs_ui_va", "l3_abs_ui_va",
                   "l1_grid_minus_ct_w", "l2_grid_minus_ct_w", "l3_grid_minus_ct_w", "total_grid_minus_ct_w",
                   "request_hex", "response_hex"]
        writer = csv.DictWriter(output, fieldnames=columns)
        writer.writeheader()
        cycles, good = {}, True
        emit("DAY", day=DAY, lo_utc=lo, hi_exclusive_utc=hi, installed=INSTALLED, scope="wide_power_frames")
        for slot in (1, 2):
            bindings = profile(m.rows, pair[slot])
            emit("MAPPING", slot=slot, revisions={k: bindings[k]["mapping_revision"] for k in totals(slot).values()})
            stream = frames(m.rows, slot, bindings, lo, hi)
            cycles[slot], ok = export_slot(writer, slot, bindings, stream, lo, hi)
            good = good and ok
        pairs = compare_cycles(cycles[1], cycles[2])
        emit("PAIR_UID", **pairs)
        return good and pairs["common"] > 0 and not any(
            pairs[k] for k in ("only_1", "only_2", "out_of_order_or_late"))
    finally:
        db.rollback()


def main():
    from standalone import app as m
    from pymysql.err import MySQLError
    with m.app.app_context():
        try:
            anchor = check_anchor(wide_cycle_report(m, ANCHOR, archived=True))
            emit("ANCHOR", cycle=ANCHOR, state="PASS", **anchor)
            matched = True
        except (KeyError, ValueError, TypeError, TimeoutError, MySQLError) as exc:
            emit("ANCHOR", cycle=ANCHOR, state="REVIEW", reason=type(exc).__name__)
            matched = False
    with m.app.app_context():
        day_ok = export_day(m, sys.stdout)
    ok = matched and day_ok
    emit("WIRE_DAY", state="PASS" if ok else "REVIEW", day_checks_ok=day_ok,
         physical_verified=False, G7="OPEN")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
