"""Reconcile the #196 operator export with bounded exact poll lookups and installed handlers."""
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import re
import sys

from standalone import archive_integrity as ai
from standalone.paired_snapshot import MAX_PAIR_SKEW

START = datetime(2026, 12, 11, 22)
STOP = START + timedelta(days=1)


def emit(name, **data):
    print(name, json.dumps(data, default=str), flush=True)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read_export(stream):
    """Keep only identities and timestamps, never parse or print the raw packet columns."""
    valid = {1: {}, 2: {}}
    rejected = {}
    prev = {1: START, 2: START}
    gaps = {1: [], 2: []}
    seen = set()
    for row in csv.DictReader(stream):
        slot, poll, frame = int(row["slot"]), int(row["poll_id"]), int(row["frame_id"])
        at = datetime.fromisoformat(row["captured_utc"])
        require(at.tzinfo == timezone.utc, "UTC required")
        at = at.replace(tzinfo=None)
        require(slot in valid and prev[slot] <= at < STOP and poll > 0 and frame > 0
                and poll not in seen and len(seen) < 20000, "invalid #196 identity or time")
        seen.add(poll)
        uid = row["poll_uid"]
        record = (slot, poll, frame, at)
        if not uid:
            require(row["invalid"] and len(rejected) < 128, "unclassified rejection")
            rejected[poll] = record
            continue
        require(re.fullmatch(f"v100p_[0-9a-f]{{32}}_0{slot}", uid) and not row["invalid"]
                and uid[:-3] not in valid[slot], "bad UID or unexpected field rejection")
        if (at-prev[slot]).total_seconds() > 45:
            gaps[slot].append((prev[slot], at))
        prev[slot] = at
        valid[slot][uid[:-3]] = record
    for slot in valid:
        if (STOP-prev[slot]).total_seconds() > 45:
            gaps[slot].append((prev[slot], STOP))
    return valid, rejected, gaps


def split(valid):
    a, b = valid[1], valid[2]
    missing = a.keys() ^ b.keys()
    deltas = {key: (b[key][3]-a[key][3]).total_seconds() for key in a.keys() & b.keys()}
    skew = {key: s for key, s in deltas.items() if not 0 <= s <= MAX_PAIR_SKEW}
    return missing, skew


def reconcile(query, valid, rejected):
    missing, skew = split(valid)
    rejected_uids = {}
    if rejected:
        rows = query("SELECT id,poll_uid FROM rakurs_modbus_poll_runs WHERE id IN ("
                     + ",".join(["%s"]*len(rejected)) + ")", tuple(rejected))
        for r in rows:
            uid = r["poll_uid"]
            require(ai.UID.fullmatch(uid) and uid.startswith("v100p_") and uid not in rejected_uids,
                    "unrecognized poll UID")
            rejected_uids[uid] = rejected[r["id"]]
        require(len(rejected_uids) == len(rejected), "archived poll absent")
    affected = missing | skew.keys() | {u[:-3] for u in rejected_uids}
    groups = defaultdict(list)
    for r in ai.poll_details(query, affected):
        groups[r["poll_uid"][:-3]].append(r)
    codes, outcomes, timing, identified = Counter(), Counter(), Counter(), set()
    for batch in sorted(affected):
        polls = groups[batch]
        by_uid = {p["poll_uid"]: p for p in polls}
        info = ai.diagnostics(batch, polls)
        for slot in (1, 2):
            uid = f"{batch}_0{slot}"
            expected = rejected_uids.get(uid) or valid[slot].get(batch)
            p = by_uid.get(uid)
            if expected is None:
                require(p is None or p["frame_id"] is None or not START <= p["captured_at_utc"] < STOP,
                        "unaccounted in-day frame")
                continue
            require(p and (p["device_id"], p["poll_id"], p["frame_id"], p["captured_at_utc"]) == expected,
                    "CSV and archived frame IDs or capture times differ")
            reason = ai.failure_code(p)
            if uid in rejected_uids:
                codes[f"{slot}/{reason or 'wire_or_metadata_review'}"] += 1
                if reason:
                    identified.add(uid)
            else:
                require(not reason, "poll metadata conflicts with accepted frame")
        if batch in missing:
            absent = 2 if batch in valid[1] else 1
            uid = f"{batch}_0{absent}"
            if uid in rejected_uids:
                outcomes["counterpart_rejected"] += 1
            elif uid not in by_uid:
                outcomes["poll_not_observed_or_not_persisted"] += 1
            elif by_uid[uid]["frame_id"] is None:
                outcomes["poll_without_frame"] += 1
            else:
                outcomes["outside_day"] += 1
        if batch in skew:
            pair = next(r for r in info["pairs"] if r["address"] == 584)
            require(pair["seconds"] == skew[batch] and pair["state"] != "within_limit", "pair timing")
            timing[pair["state"]] += 1
            timing["over_batch_limit"] += int(info["span_exceeded"])
    emit("POLL_CAUSES", unique_affected_batches=len(affected), rejected=len(rejected), codes=codes,
         explained_by_archive=len(identified), unmatched=outcomes, pair_timing=timing)
    return len(identified) == len(rejected)


def handler(web, start, end, target=None):
    from standalone import archive_modbus_blueprint as archive_modbus_routes
    with web.app.test_request_context("/api/v1/archive/gaps", query_string={
            "start": start.isoformat()+"Z", "end": end.isoformat()+"Z"}):
        response = archive_modbus_routes.archive_gap_report()
        r = response.get_json()
        require(response.status_code == 200 and r.get("state") == "available" and
                r.get("data_source") == "mysql" and r["energy_coverage_claimed"] is False,
                "archive handler unavailable")
        unsupported = Decimal(str(r["unsupported_seconds"]))
        require(sum(Decimal(str(g["seconds"])) for g in r["gaps"]) == unsupported and
                unsupported + Decimal(str(r["supported_observation_seconds"])) ==
                Decimal(str(r["elapsed_seconds"])), "gap duration accounting")
        emit("GAP_HANDLER", start_utc=start, end_utc=end, reasons=r["reason_counts"],
             failures=r["failure_counts"], unsupported_seconds=unsupported,
             verified=r["verified_batches"], observed=r["observed_batches"])
        require(r["verified_batches"] and unsupported > 0, "expected a mixed diagnostic window")
        if target:
            point, = (p for p in r["batches"] if p["batch_id"] == target)
            require(point["reason"] != "verified_batch" and any(
                p["address"] == 584 and p["state"] != "within_limit" for p in point["pairs"]),
                "late pair counted or hidden")
            emit("LATE_PAIR", uid=target, reason=point["reason"], pairs=point["pairs"])
        else:
            require(any(g["reason"] != "no_observation_at_window_edge" and
                        Decimal(str(g["seconds"])) > 0 for g in r["gaps"]), "interior gap hidden")


def main():
    from standalone import app as web, archive_modbus_blueprint as archive_modbus_routes
    valid, rejected, gaps = read_export(sys.stdin)
    missing, skew = split(valid)
    require([len(valid[s]) for s in (1,2)] == [7976,7960] and len(rejected) == 56 and
            len(missing) == 16 and len(skew) == 37 and [len(gaps[s]) for s in (1,2)] == [4,4],
            "expected original #196 export")
    for slot, intervals in gaps.items():
        emit("WIRE_GAPS_UTC", slot=slot, intervals=intervals)
    with web.app.app_context():
        db = web.conn()
        try:
            with db.cursor() as cur:
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            def query(sql, args):
                return web.rows(sql.replace("SELECT ", "SELECT /*+ MAX_EXECUTION_TIME(1800) */ ", 1), args)
            classified = reconcile(query, valid, rejected)
        finally:
            db.rollback()
    pad = timedelta(seconds=50)
    target = max(skew, key=lambda k: abs(skew[k]))
    at = valid[1][target][3]
    handler(web, at-pad, at+pad, target)
    # Use a distinct gap so a single episode cannot satisfy both checks.
    a, b = next((a,b) for a,b in gaps[1] if b < at-pad or a > at+pad)
    handler(web, a-pad, b+pad)
    emit("PAIR_INTEGRITY", handlers="PASS", archive_classification="COMPLETE" if classified else "REVIEW",
         day_repaired=False, browser_verified=False, physical_verified=False, G7="OPEN")
    return 0 if classified else 2


if __name__ == "__main__":
    sys.exit(main())
