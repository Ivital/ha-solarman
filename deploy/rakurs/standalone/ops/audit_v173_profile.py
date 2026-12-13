"""Compare exact wide replay with separate latest-record inventory. No device I/O."""
import argparse
from collections import Counter
from datetime import timedelta
import re
from time import perf_counter

from standalone.ops.audit_v169_coverage import emit, field_latest, sample_state
from standalone.paired_snapshot import (FIELD_LAYOUT, WIDE_REVIEW_MAX_BINDINGS,
    WIDE_REVIEW_UID, WIDE_SPANS, physical_pair, numeric, wide_cycle_report)
from standalone.site_measurement import evidence_layout
from standalone.verified_decode import binding_span

LAYOUT = {**FIELD_LAYOUT, **evidence_layout()}
MASTER = {f"p3_{n:04d}" for n in range(113, 120)} | {"v1053_0217"}


def projection_reason(item):
    key = item["field"]
    if item["projection_state"] != "not_projected":
        return item["projection_state"]
    if key not in LAYOUT:
        return "outside_paired_layout"
    if item["slot"] != 1 and key in MASTER:
        return "master_only"
    if item["unit"] != LAYOUT[key][1]:
        return "unit_mismatch"
    if numeric(item["stored"]) is None:
        return "no_numeric_sample"
    return "expected_projection_missing"


def in_wide_span(b):
    return b["function_code"] == 3 and any(
        start <= b["start_address"] and
        b["start_address"] + binding_span(b) <= start + size
        for start, size in WIDE_SPANS)


def inventory(m, report):
    latest_only = report is None
    report = report or {"outside_cycle": [], "fields": []}
    outside = {(x["slot"], x["field"]) for x in report["outside_cycle"]}
    covered = {(x["slot"], x["field"]): x for x in report["fields"]}
    bindings = m.rows(
        "SELECT b.*,f.field_key FROM rakurs_decoder_bindings b "
        "JOIN rakurs_modbus_fields f ON f.id=b.field_id "
        "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
        "WHERE b.enabled=1 AND b.device_id IN (1,2) AND d.kind='inverter' "
        "ORDER BY b.device_id,b.field_id LIMIT %s", (WIDE_REVIEW_MAX_BINDINGS+1,))
    keys = {(b["device_id"], b["field_key"]) for b in bindings}
    if (not bindings or len(bindings) > WIDE_REVIEW_MAX_BINDINGS or
            len(keys) != len(bindings) or {d for d, _ in keys} != {1, 2}):
        raise ValueError("Unexpected profile size or devices")
    if not latest_only and (keys != outside | covered.keys() or outside & covered.keys()
            or len(keys) != report["profile_enabled"]
            or len(covered) != len(report["fields"]) or len(outside) != len(report["outside_cycle"])
            or len(covered) != report["covered_bindings"]):
        raise ValueError("Profile changed or duplicate keys")
    if latest_only:
        try:
            plan = m.rows(
                "EXPLAIN SELECT MAX(observed_at_utc) FROM rakurs_modbus_field_samples "
                "FORCE INDEX (PRIMARY) WHERE device_id=%s AND field_id=%s",
                (bindings[0]["device_id"], bindings[0]["field_id"]))
            emit("LATEST_PLAN", [{k: row.get(k) for k in ("type","key","key_len","rows","Extra")}
                                 for row in plan])
        except Exception as exc:
            if not exc.args or exc.args[0] not in (1142, 3024):
                raise
            emit("LATEST_PLAN_UNAVAILABLE", dict(mysql_error=exc.args[0]))
    # Archive diagnostics must survive a failure of the independent latest read.
    for key, item in covered.items():
        reason = projection_reason(item)
        if reason != "PASS" or item["state"] != "PASS":
            emit("REVIEW", dict(slot=key[0], field=key[1], signal=item.get("signal"),
                                start=item.get("start_address"), unit=item.get("unit"),
                                projection=reason, replay=item["state"], reason=item["reason"]))
    complete = True
    now = m.one("SELECT UTC_TIMESTAMP(6) AS utc")["utc"]
    for slot in (1, 2):
        subset = [b for b in bindings if b["device_id"] == slot]
        stats = dict(timeouts=0)
        started = perf_counter()
        unresolved = {}
        latest = field_latest(m, slot, [b["field_id"] for b in subset],
                              stats=stats, unresolved=unresolved, deadline=started+23)
        if unresolved:
            complete = False
            emit("SLOT_INCOMPLETE", dict(slot=slot, expected=len(subset),
                 unchecked=len(unresolved), reasons=dict(Counter(unresolved.values())),
                 first_field_ids=list(unresolved)[:8]))
        counts = Counter()
        for b in subset:
            key = slot, b["field_key"]
            item = covered.get(key)
            if item and item["mapping_revision"] != b["mapping_revision"]:
                raise ValueError("Mapping changed since replay")
            row = latest.get(b["field_id"])
            status = sample_state(row, b, slot)
            stamp = row and row.get("observed_at_utc")
            if b["field_id"] in unresolved:
                status = "unchecked_" + unresolved[b["field_id"]]
            elif stamp and stamp > now:
                status = "future_record"
            elif stamp and stamp < now - timedelta(days=7):
                status += "_older_than_7d"
            scope = "cycle" if item else "outside"
            if latest_only:
                scope = "wide_span" if in_wide_span(b) else "outside_span"
            counts[scope + "/" + status] += 1
            reason = projection_reason(item) if item else None
            detail = dict(slot=slot, field=key[1], fc=b["function_code"],
                          start=b["start_address"], span=binding_span(b),
                          revision=b["mapping_revision"], scope=scope,
                          latest=stamp, latest_status=status, projection=reason,
                          replay=item and item["state"], reason=item and item["reason"])
            emit("PROFILE_FIELD", detail)
        emit("SLOT_SUMMARY", dict(slot=slot, total=len(subset), checked=len(subset)-len(unresolved), counts=dict(counts),
                                  elapsed_ms=round((perf_counter()-started)*1000), **stats))
    return complete


def main():
    from standalone import app as m
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--archive")
    mode.add_argument("--latest-only", action="store_true", help="Inventory only, no archived or live replay")
    args = parser.parse_args()
    if not re.fullmatch("[a-f0-9]{40}", args.sha) or (
            args.archive is not None and not WIDE_REVIEW_UID.fullmatch(args.archive)):
        parser.error("Invalid SHA or archive UID")
    with m.app.app_context():
        report = None
        if args.latest_only:
            emit("LATEST_ONLY", dict(sha=args.sha, replay=False, scope="enabled_bindings"))
        else:
            report = wide_cycle_report(m, args.archive, archived=bool(args.archive), budget_seconds=25)
            emit("CYCLE_SUMMARY", dict(sha=args.sha, **{k: report.get(k) for k in (
                "cycle", "state", "reason", "first_at", "last_at", "span_seconds", "review_mode",
                "profile_enabled", "covered_bindings", "counts", "projection_counts")}))
            if not report.get("fields"):
                raise SystemExit(2)
        db = m.conn()
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION MAX_EXECUTION_TIME=2000")
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            if args.latest_only and physical_pair(m.parallel_registered_devices()) is None:
                raise ValueError("Physical pair not confirmed")
            complete = inventory(m, report)
        finally:
            db.rollback()
    if not complete:
        print("PROFILE_INVENTORY=PARTIAL G7=OPEN")
        raise SystemExit(2)
    print("PROFILE_INVENTORY=COMPLETE G7=OPEN")
    if report and report["state"] == "FAIL":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
