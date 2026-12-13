"""Read-only replay at the exact per-binding times from a completed inventory.

Different times are intentional. No simultaneous pair, live API, or physical
calibration claim. No identity words, packet payloads or text values in logs.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
import re
import sys
from time import monotonic

from standalone.ops.audit_v169_coverage import emit
from standalone.ops.audit_v173_profile import in_wide_span
from standalone.paired_snapshot import compare_wide_binding, physical_pair, WIDE_REVIEW_MAX_BINDINGS
from standalone.verified_decode import binding_span, decode_binding, parse_json


def read_inventory(lines):
    fields = {}
    slots = {}
    source = None
    complete = False
    for line in lines:
        tag, _, data = line.strip().partition(" ")
        if complete or len(line) > 16384:
            raise ValueError("Invalid inventory boundary")
        if tag == "LATEST_ONLY" and source is None:
            item = json.loads(data)
            source = item["sha"]
            if (not re.fullmatch("[0-9a-f]{40}", source) or item["replay"] is not False
                    or item["scope"] != "enabled_bindings"):
                raise ValueError("Wrong profile mode")
        elif tag == "PROFILE_FIELD":
            item = json.loads(data)
            key = item["slot"], item["field"]
            if (key in fields or key[0] not in (1, 2) or len(fields) >= WIDE_REVIEW_MAX_BINDINGS
                    or item["latest_status"] != "bound_current_evidence"):
                raise ValueError("Duplicate, stale or incomplete inventory")
            item["stamp"] = datetime.fromisoformat(item["latest"])
            fields[key] = item
        elif tag == "SLOT_SUMMARY":
            item = json.loads(data)
            slot = item["slot"]
            if slot in slots or item["total"] != item["checked"] or not item["total"]:
                raise ValueError("Incomplete slot")
            slots[slot] = item["total"]
        elif tag == "PROFILE_INVENTORY=COMPLETE" and data == "G7=OPEN":
            complete = True
        elif tag not in ("LATEST_PLAN", "LATEST_PLAN_UNAVAILABLE"):
            raise ValueError("Unexpected inventory record")
    if (not complete or not source or set(slots) != {1, 2}
            or dict(Counter(k[0] for k in fields)) != slots):
        raise ValueError("Missing or incomplete inventory")
    return source, fields


def select_targets(fields, bindings, now):
    keyed = {(b["device_id"], b["field_key"]): b for b in bindings}
    if keyed.keys() != fields.keys() or len(keyed) != len(bindings):
        raise ValueError("Binding set changed")
    targets = defaultdict(list)
    for key, b in keyed.items():
        x = fields[key]
        scope = "wide_span" if in_wide_span(b) else "outside_span"
        if ((x["revision"], x["start"], x["span"], x["fc"], x["scope"]) !=
                (b["mapping_revision"], b["start_address"], binding_span(b), b["function_code"], scope)
                or x["stamp"].tzinfo is not None or x["stamp"] > now):
            raise ValueError("Binding revision, scope or timestamp mismatch")
        if scope == "outside_span":
            targets[key[0]].append((b, x["stamp"]))
    return targets


def stored_rows(m, slot, batch):
    # All row identities include the original DATETIME(6). No newest-value fallback.
    where = " OR ".join("(fs.field_id=%s AND fs.observed_at_utc=%s)" for _ in batch)
    params = (slot,) + tuple(v for b, t in batch for v in (b["field_id"], t))
    return m.rows(
        "SELECT /*+ MAX_EXECUTION_TIME(1800) */ fs.field_id,fs.observed_at_utc AS sample_stamp,"
        "fs.value_decimal AS sample_decimal,fs.value_text AS sample_text,fs.raw_registers_json AS sample_words,"
        "fs.quality AS sample_quality,fs.ingest_source AS sample_source,"
        "e.frame_id AS evidence_frame_id,e.poll_id AS evidence_poll_id,"
        "e.mapping_revision AS evidence_revision,e.signal_id AS evidence_signal_id,"
        "s.observed_at_utc AS signal_stamp,s.value_decimal AS signal_decimal,"
        "s.quality AS signal_quality,s.ingest_source AS signal_source "
        "FROM rakurs_modbus_field_samples fs FORCE INDEX (PRIMARY) "
        "LEFT JOIN rakurs_decoded_evidence e FORCE INDEX (PRIMARY) ON e.device_id=fs.device_id "
        "AND e.field_id=fs.field_id AND e.observed_at_utc=fs.observed_at_utc "
        "LEFT JOIN rakurs_samples s ON s.device_id=e.device_id AND s.signal_id=e.signal_id "
        "AND s.observed_at_utc=e.observed_at_utc WHERE fs.device_id=%s AND ("+where+")", params)


def load_frame(cur, slot, fid, group):
    from standalone.decoder_worker import FRAME_SQL, verified_frame, identity_for
    cur.execute(FRAME_SQL+"WHERE f.id=%s", (fid,))
    raw = cur.fetchone()
    if not raw:
        return None, {}, "PARTIAL", "frame_or_fingerprint_missing"
    if raw["device_id"] != slot or raw["slave_id"] != slot:
        return None, {}, "FAIL", "frame_device_mismatch"
    cur.execute("SELECT status,quality,request_count,response_count,exception_count "
                "FROM rakurs_modbus_poll_runs WHERE device_id=%s AND id=%s", (slot, raw["poll_id"]))
    poll = cur.fetchone()
    if (not poll or poll["status"] != "complete" or poll["quality"] != "good"
            or poll["request_count"] != poll["response_count"] or not poll["response_count"]
            or poll["exception_count"]):
        return None, {}, "PARTIAL", "incomplete_poll"
    frame = verified_frame(cur, raw)
    addresses = {int(k) for b, _, _ in group for k in parse_json(b["identity_words_json"])}
    return frame, identity_for(cur, frame, addresses), None, None


def replay_slot(m, cur, slot, targets, deadline):
    groups = defaultdict(list)
    states = Counter()
    reasons = Counter()
    started = monotonic()

    def record(b, stamp, row, state, reason):
        states[state] += 1
        if state != "PASS":
            reasons[reason] += 1
        emit("REPLAY_FIELD" if state == "PASS" else "REPLAY_ISSUE",
             dict(slot=slot, field=b["field_key"], address=b["start_address"],
                  at=stamp, revision=b["mapping_revision"], frame=row.get("evidence_frame_id"),
                  poll=row.get("evidence_poll_id"), signal=b["signal_key"], state=state, reason=reason))

    for i in range(0, len(targets), 8):
        batch = targets[i:i+8]
        if monotonic() >= deadline:
            for b, t in batch:
                record(b, t, {}, "PARTIAL", "slot_budget")
            continue
        try:
            rows = stored_rows(m, slot, batch)
        except Exception as exc:
            if not exc.args or exc.args[0] != 3024:
                raise
            for b, t in batch:
                record(b, t, {}, "PARTIAL", "storage_timeout")
            continue
        saved = {(r["field_id"], r["sample_stamp"]): r for r in rows}
        if len(saved) != len(rows) or not saved.keys() <= {(b["field_id"], t) for b, t in batch}:
            raise ValueError("Unexpected storage key")
        for b, t in batch:
            row = saved.get((b["field_id"], t), {})
            fid = row.get("evidence_frame_id")
            if fid is None:
                record(b, t, row, "PARTIAL", "sample_or_evidence_missing")
            else:
                groups[fid].append((b, t, row))

    for fid, group in groups.items():
        if monotonic() >= deadline:
            state, reason = "PARTIAL", "slot_budget"
        else:
            try:
                frame, identity, state, reason = load_frame(cur, slot, fid, group)
            except (ValueError, TypeError, ArithmeticError):
                state, reason = "FAIL", "wire_or_identity_invalid"
            except Exception as exc:
                if not exc.args or exc.args[0] != 3024:
                    raise
                state, reason = "PARTIAL", "frame_timeout"
        for b, t, row in group:
            if state:
                record(b, t, row, state, reason)
                continue
            try:
                decoded = decode_binding(b, frame, identity)
                status, why = compare_wide_binding(b, frame, decoded, row)
            except (ValueError, TypeError, KeyError, ArithmeticError):
                status, why = "FAIL", "decode_or_storage_invalid"
            record(b, t, row, status, why)
    if sum(states.values()) != len(targets):
        raise ValueError("Replay accounting mismatch")
    emit("OUTSIDE_SLOT", dict(slot=slot, fields=len(targets), referenced_frames=len(groups),
         counts=dict(states), problems=dict(reasons), elapsed_ms=round((monotonic()-started)*1000)))
    return states


def main():
    from standalone import app as m
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", required=True)
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{40}", args.sha):
        parser.error("Expected release SHA")
    source, fields = read_inventory(sys.stdin)
    emit("OUTSIDE_INPUT", dict(sha=args.sha, inventory_sha=source, bindings=len(fields)))
    counts = Counter()
    with m.app.app_context():
        db = m.conn()
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION MAX_EXECUTION_TIME=2000")
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                if physical_pair(m.parallel_registered_devices()) is None:
                    raise ValueError("Unconfirmed device pair")
                now = m.one("SELECT UTC_TIMESTAMP(6) AS utc")["utc"]
                bindings = m.rows(
                    "SELECT b.*,f.field_key,f.unit AS field_unit,s.unit AS signal_unit,s.signal_key "
                    "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                    "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                    "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                    "WHERE b.enabled=1 AND b.device_id IN (1,2) AND d.kind='inverter' "
                    "ORDER BY b.device_id,b.field_id LIMIT %s", (WIDE_REVIEW_MAX_BINDINGS+1,))
                targets = select_targets(fields, bindings, now)
                for slot in (1, 2):
                    counts.update(replay_slot(m, cur, slot, targets[slot], monotonic()+21))
        finally:
            db.rollback()
    result = "FAIL" if counts["FAIL"] else "PARTIAL" if not counts or counts["PARTIAL"] else "PASS"
    emit("OUTSIDE_REPLAY", dict(state=result, counts=dict(counts), same_cycle=False,
                                api_verified=False, physical_verified=False, G7="OPEN"))
    raise SystemExit({"PASS": 0, "FAIL": 1, "PARTIAL": 2}[result])


if __name__ == "__main__":
    main()
