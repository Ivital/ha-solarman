#!/usr/bin/env python3
"""Additive commissioning for verified load power (p3_0204..p3_0207) and losses (p3_0195, p3_0142).

Dry run reads only (MYSQL_WRITES=0). Apply requires explicit operator approval,
installed verified_decode.py matching both /opt/rakurs and /opt/rakurs-decoder,
and exact multi-variant firmware identities copied from existing enabled bindings.
Preserves rakurs_decoder_progress checkpoint and all existing bindings. No Modbus I/O.
"""
import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

from standalone.commission_production_pair import connect, EXPECTED
from standalone.commission_dashboard_signals import seed_new
from standalone.decoder_worker import FRAME_SQL, verified_frame, identity_for
from standalone.verified_decode import (
    approved_mapping_revisions,
    decode_binding,
    parse_json,
    rule_revision,
)

EXPECTED_CATALOG = 627
EXPECTED_BEFORE_BINDINGS = 426
EXPECTED_NEW_BINDINGS = 12
TEMPLATE_FIELD_KEY = "p3_0156"
IDENTITY_ADDRESSES = {3, 4, 5, 6, 7, 11, 12, 14, 15, 17, 18, 19, 20}
EVIDENCE = (
    "Reconciled 2026-12-21 DB audit: atomic single-frame load (ExtCT+InvOut=LoadCons, 0W diff) "
    "and per-inverter losses (Bat+PV1..4-InvOut; daily 514..536); per-device only, no shared aggregation"
)

LOAD_PAIR_RULE = {
    "mode": "deye_sum_s32_pairs",
    "scale": "1",
    "minimum": "-120000",
    "maximum": "120000",
    "word_offsets": [0, 17, 75, 89],
}
POWER_LOSSES_RULE = {
    "mode": "deye_power_losses",
    "scale": "1",
    "minimum": "-40000",
    "maximum": "40000",
    "invalid_components": [65535],
    "word_offsets": [0, 46, 82, 83, 84, 85, 104],
}
DAILY_LOSSES_RULE = {
    "mode": "deye_daily_losses",
    "scale": "0.1",
    "minimum": "-500",
    "maximum": "500",
    "invalid_components": [65535],
    "word_offsets": [0, 1, 6, 7, 12, 15, 22],
}

FIELDS = (
    ("p3_0204", "Load L1 Power", "W", [616, 633, 691, 705], LOAD_PAIR_RULE, (1, 2), (650, 656)),
    ("p3_0205", "Load L2 Power", "W", [617, 634, 692, 706], LOAD_PAIR_RULE, (1, 2), (651, 657)),
    ("p3_0206", "Load L3 Power", "W", [618, 635, 693, 707], LOAD_PAIR_RULE, (1, 2), (652, 658)),
    ("p3_0207", "Load Power", "W", [619, 636, 694, 708], LOAD_PAIR_RULE, (1, 2), (653, 659)),
    ("p3_0195", "Power losses", "W", [590, 636, 672, 673, 674, 675, 694], POWER_LOSSES_RULE, (1, 2), None),
    ("p3_0142", "Today Losses", "kWh", [514, 515, 520, 521, 526, 529, 536], DAILY_LOSSES_RULE, (1, 2), None),
)


def _s32(lo, hi):
    v = (hi << 16) | lo
    return v - (1 << 32) if v & (1 << 31) else v


def build_identity_variants(template_variants, base_revision, rule, serial, fc, start, count):
    """Clone exact approved firmware identities from an existing binding and re-hash for this rule."""
    if not template_variants:
        return None
    out = []
    for item in template_variants:
        identity = item["identity"]
        rev = rule_revision(rule, identity, serial, fc, start, count)
        cloned = {
            "identity": identity,
            "base_revision": base_revision,
            "mapping_revision": rev,
        }
        for meta_key in ("approval", "identity_frame_id", "approved_at_utc"):
            if meta_key in item:
                cloned[meta_key] = item[meta_key]
        out.append(cloned)
    return out


def plans(cur):
    cur.execute(
        "SELECT d.id,d.serial_number,d.model,p.modbus_address FROM rakurs_devices d "
        "JOIN rakurs_parallel_members p ON p.device_id=d.id "
        "WHERE d.kind='inverter' AND p.member_kind='physical' "
        "AND p.member_verified=1 AND p.transport_verified=1 ORDER BY d.id"
    )
    devices = list(cur.fetchall())
    if {d["id"]: d["serial_number"] for d in devices} != EXPECTED:
        raise ValueError("Physical device identity mismatch")
    cur.execute("SELECT COUNT(*) AS n FROM rakurs_modbus_fields")
    if cur.fetchone()["n"] != EXPECTED_CATALOG:
        raise ValueError("Expected exact 627-field catalog")
    cur.execute(
        "SELECT device_id,field_id,signal_id,mapping_revision,enabled "
        "FROM rakurs_decoder_bindings ORDER BY device_id,field_id"
    )
    existing = list(cur.fetchall())
    if len(existing) != EXPECTED_BEFORE_BINDINGS or any(not b["enabled"] for b in existing):
        raise ValueError(f"Expected exact {EXPECTED_BEFORE_BINDINGS} enabled baseline bindings, got {len(existing)}")

    templates = {}
    for d in devices:
        did = d["id"]
        if d["modbus_address"] != did or d["model"] != "SUN-20K-SG05LP3-EU-SM2":
            raise ValueError("Model or slave mismatch")
        cur.execute(
            "SELECT b.identity_words_json, b.identity_variants_json "
            "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
            "WHERE b.device_id=%s AND f.field_key=%s AND b.enabled=1 LIMIT 1",
            (did, TEMPLATE_FIELD_KEY),
        )
        tpl = cur.fetchone()
        if not tpl:
            raise ValueError(f"Missing template binding {TEMPLATE_FIELD_KEY} for device {did}")
        canonical_id = parse_json(tpl["identity_words_json"])
        if set(canonical_id) != {str(a) for a in IDENTITY_ADDRESSES}:
            raise ValueError(f"Unexpected canonical identity keys for device {did}")
        templates[did] = (canonical_id, parse_json(tpl["identity_variants_json"]))

    result = []
    for d in devices:
        did = d["id"]
        serial = d["serial_number"]
        canonical_id, tpl_variants = templates[did]
        for key, name, unit, addresses, rule, slots, load_check in FIELDS:
            if did not in slots:
                continue
            cur.execute("SELECT id,field_name,unit FROM rakurs_modbus_fields WHERE field_key=%s", (key,))
            f = cur.fetchone()
            if not f or f["field_name"] != name or f["unit"] != unit:
                raise ValueError(f"Catalog metadata mismatch for {key}: {f}")
            field_id = f["id"]
            if any(b["device_id"] == did and b["field_id"] == field_id for b in existing):
                raise ValueError(f"Existing binding conflict for device {did} {key}")
            start = min(addresses)
            word_count = len(addresses)
            span_end = max(addresses)
            cur.execute(
                FRAME_SQL
                + "WHERE p.device_id=%s AND p.slave_id=%s AND f.status='ok' "
                "AND p.quality='good' AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                "AND f.function_code=3 AND f.start_address<=%s "
                "AND f.start_address+f.requested_count>%s "
                "AND f.captured_at_utc>=UTC_TIMESTAMP(6)-INTERVAL 30 MINUTE "
                "ORDER BY f.captured_at_utc DESC,f.id DESC LIMIT 1",
                (did, did, start, span_end),
            )
            raw = cur.fetchone()
            if not raw:
                raise ValueError(f"Missing recent atomic frame for device {did} {key}")
            frame = verified_frame(cur, raw)
            observed_id = identity_for(cur, frame, IDENTITY_ADDRESSES)
            if set(observed_id) != {str(a) for a in IDENTITY_ADDRESSES}:
                raise ValueError(f"Incomplete observed identity for device {did} {key}")
            obs_serial = b"".join(observed_id[str(a)].to_bytes(2, "big") for a in range(3, 8)).decode("ascii")
            if obs_serial != serial:
                raise ValueError(f"Archive serial mismatch for device {did}")

            base_rev = rule_revision(rule, canonical_id, serial, 3, start, word_count)
            variants = build_identity_variants(tpl_variants, base_rev, rule, serial, 3, start, word_count)
            b = dict(
                device_id=did,
                field_id=field_id,
                signal_id=None,
                serial_number=serial,
                function_code=3,
                start_address=start,
                word_count=word_count,
                rule_json=rule,
                identity_words_json=canonical_id,
                identity_variants_json=variants,
                mapping_revision=base_rev,
                field_unit=unit,
                signal_unit=None,
            )
            revs = approved_mapping_revisions(b)
            if len(revs) != 1 + len(variants or []):
                raise ValueError(f"Unexpected variant revision count for device {did} {key}")

            decoded = decode_binding(b, frame, observed_id)
            if not decoded or decoded["state"] != "good":
                raise ValueError(f"Candidate not eligible for device {did} {key}: {decoded}")

            extra = ""
            if load_check is not None:
                lo_a, hi_a = load_check
                w_lo = frame["words"][lo_a - frame["start_address"]]
                w_hi = frame["words"][hi_a - frame["start_address"]]
                ref_load = Decimal(_s32(w_lo, w_hi))
                diff = abs(decoded["value_decimal"] - ref_load)
                if diff > Decimal("2"):
                    raise ValueError(
                        f"Load cross-check failed device {did} {key}: "
                        f"decoded={decoded['value_decimal']} ref={ref_load}"
                    )
                extra = f" ref_load={ref_load} diff={diff}"

            print(
                f"PLAN dev={did} {key} ({name}) val={decoded['value_decimal']} {unit} "
                f"frame={frame['frame_id']} variants={len(variants or [])}{extra}",
                flush=True,
            )
            result.append((key, b))

    if len(result) != EXPECTED_NEW_BINDINGS:
        raise ValueError(f"Expected {EXPECTED_NEW_BINDINGS} candidate bindings, got {len(result)}")
    return existing, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.apply:
        print("Type APPROVE-LOAD-LOSSES-BINDINGS: ", end="", file=sys.stderr, flush=True)
        with open("/dev/tty", encoding="utf-8") as tty:
            if tty.readline().strip() != "APPROVE-LOAD-LOSSES-BINDINGS":
                raise PermissionError("Explicit operator approval required")
        from standalone import verified_decode
        src_bytes = Path(verified_decode.__file__).read_bytes()
        for target in (
            Path("/opt/rakurs/standalone/verified_decode.py"),
            Path("/opt/rakurs-decoder/standalone/verified_decode.py"),
        ):
            if target.read_bytes() != src_bytes:
                raise ValueError(f"Installed runtime does not match commissioning code: {target}")

    db = connect()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            existing, ready = plans(cur)
        db.rollback()
        if not args.apply:
            print(
                f"LOAD_LOSSES_REVIEW=PASS NEW_FIELDS=0 NEW_BINDINGS={len(ready)} "
                "MYSQL_WRITES=0 MODBUS_COMMANDS=0",
                flush=True,
            )
            return

        db.begin()
        with db.cursor() as cur:
            cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1 FOR UPDATE")
            checkpoint = cur.fetchone()
            if not checkpoint:
                raise ValueError("Missing decoder progress")
            cur.execute(
                "SELECT device_id,field_id,signal_id,mapping_revision,enabled "
                "FROM rakurs_decoder_bindings ORDER BY device_id,field_id FOR UPDATE"
            )
            if list(cur.fetchall()) != existing:
                raise ValueError("Bindings changed since review")
            cache = {}
            for key, b in ready:
                cur.execute(
                    "INSERT INTO rakurs_decoder_bindings "
                    "(device_id,field_id,signal_id,serial_number,mapping_revision,function_code,"
                    "start_address,word_count,rule_json,identity_words_json,identity_variants_json,"
                    "evidence_note,approved_at_utc,enabled) "
                    "VALUES (%s,%s,NULL,%s,%s,3,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6),1)",
                    (
                        b["device_id"],
                        b["field_id"],
                        b["serial_number"],
                        b["mapping_revision"],
                        b["start_address"],
                        b["word_count"],
                        json.dumps(b["rule_json"], ensure_ascii=False),
                        json.dumps(b["identity_words_json"], ensure_ascii=False),
                        json.dumps(b["identity_variants_json"], ensure_ascii=False)
                        if b["identity_variants_json"] is not None
                        else None,
                        EVIDENCE,
                    ),
                )
                if not seed_new(db, cur, b, cache):
                    raise ValueError(f"No verified seed for device {b['device_id']} {key}")
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_decoder_bindings WHERE enabled=1")
            total = cur.fetchone()["n"]
            if total != EXPECTED_BEFORE_BINDINGS + EXPECTED_NEW_BINDINGS:
                raise ValueError(f"Unexpected enabled binding count: {total}")
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_modbus_fields")
            if cur.fetchone()["n"] != EXPECTED_CATALOG:
                raise ValueError("Unexpected catalog count")
        db.commit()
        print(
            f"LOAD_LOSSES_APPLIED=PASS NEW_FIELDS=0 NEW_BINDINGS={EXPECTED_NEW_BINDINGS} "
            f"TOTAL_ENABLED={EXPECTED_BEFORE_BINDINGS + EXPECTED_NEW_BINDINGS} "
            f"CHECKPOINT_PRESERVED={checkpoint['last_poll_id']} MODBUS_COMMANDS=0",
            flush=True,
        )
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main()
