"""Compare exact wide replay with separate latest-record inventory. No device I/O."""
import argparse
from collections import Counter
from datetime import timedelta
import re
from time import perf_counter

from standalone.ops.audit_v169_coverage import emit, field_latest, sample_state
from standalone.paired_snapshot import (FIELD_LAYOUT, WIDE_REVIEW_MAX_BINDINGS,
    WIDE_REVIEW_UID, numeric, wide_cycle_report)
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


def inventory(m, report):
    outside = {(x["slot"], x["field"]) for x in report["outside_cycle"]}
    covered = {(x["slot"], x["field"]): x for x in report["fields"]}
    bindings = m.rows(
        "SELECT b.*,f.field_key FROM rakurs_decoder_bindings b "
        "JOIN rakurs_modbus_fields f ON f.id=b.field_id "
        "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
        "WHERE b.enabled=1 AND b.device_id IN (1,2) AND d.kind='inverter' "
        "ORDER BY b.device_id,b.field_id LIMIT %s", (WIDE_REVIEW_MAX_BINDINGS+1,))
    keys = {(b["device_id"], b["field_key"]) for b in bindings}
    if (keys != outside | covered.keys() or outside & covered.keys()
            or len(keys) != len(bindings) or len(keys) != report["profile_enabled"]
            or len(covered) != len(report["fields"]) or len(outside) != len(report["outside_cycle"])
            or len(covered) != report["covered_bindings"]):
        raise ValueError("Profile changed or duplicate keys")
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
        try:
            latest = field_latest(m, slot, [b["field_id"] for b in subset], stats=stats)
        except Exception as exc:
            if not exc.args or exc.args[0] != 3024:
                raise
            complete = False
            emit("SLOT_INCOMPLETE", dict(slot=slot, expected=len(subset), mysql_error=3024,
                                        elapsed_ms=round((perf_counter()-started)*1000), **stats))
            continue
        counts = Counter()
        for b in subset:
            key = slot, b["field_key"]
            item = covered.get(key)
            if item and item["mapping_revision"] != b["mapping_revision"]:
                raise ValueError("Mapping changed since replay")
            row = latest.get(b["field_id"])
            status = sample_state(row, b, slot)
            stamp = row and row.get("observed_at_utc")
            if stamp and stamp > now:
                status = "future_record"
            elif stamp and stamp < now - timedelta(days=7):
                status += "_older_than_7d"
            scope = "cycle" if item else "outside"
            counts[scope + "/" + status] += 1
            reason = projection_reason(item) if item else None
            detail = dict(slot=slot, field=key[1], fc=b["function_code"],
                          start=b["start_address"], span=binding_span(b),
                          revision=b["mapping_revision"], scope=scope,
                          latest=stamp, latest_status=status, projection=reason,
                          replay=item and item["state"], reason=item and item["reason"])
            emit("PROFILE_FIELD", detail)
        emit("SLOT_SUMMARY", dict(slot=slot, total=len(subset), counts=dict(counts),
                                  elapsed_ms=round((perf_counter()-started)*1000), **stats))
    return complete


def main():
    from standalone import app as m
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--archive")
    args = parser.parse_args()
    if not re.fullmatch("[a-f0-9]{40}", args.sha) or (
            args.archive is not None and not WIDE_REVIEW_UID.fullmatch(args.archive)):
        parser.error("Invalid SHA or archive UID")
    with m.app.app_context():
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
            complete = inventory(m, report)
        finally:
            db.rollback()
    if not complete:
        print("PROFILE_INVENTORY=PARTIAL G7=OPEN")
        raise SystemExit(2)
    print("PROFILE_INVENTORY=COMPLETE G7=OPEN")
    if report["state"] == "FAIL":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
