"""Explicit opt-in raw candidate capture for a commissioned Deye unit.

Called only by the explicit --raw-groups worker mode. Only the existing
FC03/04 probe and raw archive are used. Candidate decoding stays offline.
"""
from time import monotonic
from .config_api import validate_ip
from .poll_worker import poll_probe, ready_devices
from . import persistent_rtu, capture_outbox
from .modbus_archive import normalize, persist
from .register_decoder import plan_candidate_reads
import os
import secrets
import logging

LOG=logging.getLogger(__name__)


def _identity(device):
    return (device["id"], device["device_key"], validate_ip(device["gateway_ip"]),
            int(device["gateway_port"]), device["transport"], int(device["slave_id"]),
            int(device["timeout_ms"]))


def capture_candidate_groups(db, device, *, maximum_seconds=60, heartbeat=None, permit=None, paired_credit=None, checkpoint=None, counter_credit=None, power_credit=None):
    """One explicitly approved read-only cycle; archive each valid raw reply.

    Revalidate switch, identity and allowlist before every group. Do not
    retry ambiguous failures, issue writes, or persist decoded candidate data.
    """
    if os.getenv("RAKURS_POLL_COMMISSIONED") != "YES" or (
            os.getenv("RAKURS_RAW_GROUP_CAPTURE_APPROVED") != "YES"):
        raise PermissionError("Commissioning and explicit raw group capture approval required")
    if type(maximum_seconds) is not int or not 1 <= maximum_seconds <= 60:
        raise ValueError("Invalid capture deadline")
    identity = _identity(device)
    plan = plan_candidate_reads()["requests"]
    deadline = monotonic() + maximum_seconds
    receipts = []
    optimized=(permit is None and checkpoint is not None and power_credit is not None
               and os.getenv("RAKURS_COVERAGE_DEDUP_APPROVED")=="YES")
    cycle_id = ("v100g_" if optimized else "v64g_") + secrets.token_hex(16)
    covered_groups=0
    if optimized:
        from .full_register_scan import coverage_until
    state = "complete"
    for ordinal, group in enumerate(plan, 1):
        # Periodic fast reads may run only outside an archive transaction.
        # Manual jobs never yield; repeat every admission check afterwards.
        if checkpoint is not None and permit is None:
            checkpoint()
        if permit is None:
            with db.cursor() as cur:
                cur.execute("SELECT enabled FROM rakurs_poll_settings WHERE id=1")
                switch = cur.fetchone()
            allowed=bool(switch and switch["enabled"])
        else:
            allowed=bool(permit())
        if not allowed:
            state = "disabled"
            break
        fresh = next((d for d in ready_devices(db) if d["id"] == device["id"]), None)
        if fresh is None or _identity(fresh) != identity:
            state = "configuration_changed"
            break
        if monotonic() + int(fresh["timeout_ms"]) / 1000 > deadline:
            state = "deadline"
            break
        if os.getenv("RAKURS_POLL_COMMISSIONED") != "YES" or (
                os.getenv("RAKURS_RAW_GROUP_CAPTURE_APPROVED") != "YES"):
            state = "approval_revoked"
            break
        if optimized and coverage_until(fresh,group["function_code"],group["start_address"],
                group["register_count"],power_credit(),counter_credit() if counter_credit else None,monotonic()) is not None:
            covered_groups+=1
            continue
        config = dict(fresh, function_code=group["function_code"],
                      register_address=group["start_address"],
                      register_count=group["register_count"])
        try:
            if heartbeat is not None:
                heartbeat()
            if monotonic() + int(config["timeout_ms"]) / 1000 > deadline:
                state = "deadline"
                break
            payload = poll_probe(config)
            item = normalize(payload)
            if (item["device_key"] != fresh["device_key"]
                    or item["slave_id"] != int(fresh["slave_id"])
                    or len(item["frames"]) != 1
                    or item["fields"] or item["signals"]):
                raise ValueError("Unexpected raw capture identity")
            frame = item["frames"][0]
            if (frame["function_code"], frame["start_address"], frame["requested_count"]) != (
                    group["function_code"], group["start_address"], group["register_count"]):
                raise ValueError("Unexpected raw capture register range")
            # Link only captures from this invocation, even after restart.
            payload = dict(payload, poll_uid=f"{cycle_id}_{ordinal:02d}")
            # Archive each independently verified raw reply before the next
            # request; no partial group is relabeled as successful telemetry.
            receipt = (capture_outbox.active.archive(db,payload,fresh,persist)
                       if capture_outbox.active is not None else persist(db,payload))
            receipts.append({"group": group, "poll_id": receipt["poll_id"],
                             "archive_status": receipt["status"],
                             "frame_status": frame["status"]})
            if frame["status"] != "ok" or receipt["status"] != "saved" or item["quality"] != "good":
                state = "partial"
                break
        except persistent_rtu.ProbeDeferred:
            state = "transport_deferred"
            break
        except (OSError, ValueError, RuntimeError) as exc:
            state = "failed_" + type(exc).__name__
            break
    supplemental = None
    if state in ("complete","partial") and (covered_groups or any(r["frame_status"]=="ok" for r in receipts)) and os.getenv("RAKURS_FULL_REGISTER_SCAN_APPROVED") == "YES":
        from .full_register_scan import capture_supplemental
        def still_allowed():
            if permit is not None:
                return permit()
            with db.cursor() as cur:
                cur.execute("SELECT enabled FROM rakurs_poll_settings WHERE id=1")
                switch = cur.fetchone()
            return bool(switch and switch["enabled"])
        # Manual jobs and incomplete core captures keep the full fallback.
        options={"paired_credit":paired_credit} if paired_credit is not None and permit is None and state=="complete" else {}
        if checkpoint is not None and permit is None:
            options["checkpoint"]=checkpoint
        if (permit is None and state=="complete"
                and os.getenv("RAKURS_WIDE_COUNTERS_APPROVED")=="YES"):
            options["counter_wide"]=True
            if counter_credit is not None:
                options["counter_credit"]=counter_credit
        if optimized and state=="complete":
            options["power_credit"]=power_credit
        supplemental = capture_supplemental(db, device, deadline=deadline,
                                            permit=still_allowed, heartbeat=heartbeat, **options)
    if optimized:
        LOG.info("Scheduled coverage device=%s state=%s planned=%d archived=%d reused=%d",
                 device["device_key"],state,len(plan),len(receipts),covered_groups)
    return {"state": state, "cycle_id": cycle_id, "planned_groups": len(plan),
            "covered_groups":covered_groups, "capture_layout":"scheduled_dedup" if optimized else "legacy",
            "supplemental": supplemental,
            "archived_groups": len(receipts), "receipts": receipts,
            "profile_verified": False, "live_ingest_allowed": False,
            "control_commands": False}
