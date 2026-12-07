"""Opt-in sequential paired physical snapshots, before the normal sweep.

No additional worker, sockets in parallel, writes to equipment, decoded
values or dashboard source changes. Existing per-device scans are retained.
An explicit batch UID links independently archived responses; a partial
batch is never represented as a complete or simultaneous measurement.
"""
import logging
import os
import secrets
from time import monotonic

from .poll_worker import (poll_probe, ready_devices, POWER_SNAPSHOT_SPANS, WIDE_PAIRED_SPANS,
                          COUNTER_SNAPSHOT_SPAN, counter_snapshot_approved)
from . import persistent_rtu, capture_outbox
from .modbus_archive import normalize, persist
from .full_register_scan import identity, SOURCE

LOG = logging.getLogger(__name__)
APPROVALS = ("RAKURS_POLL_COMMISSIONED", "RAKURS_RAW_GROUP_CAPTURE_APPROVED",
             "RAKURS_FULL_REGISTER_SCAN_APPROVED", "RAKURS_PAIRED_SNAPSHOT_APPROVED")
SPANS = ((587, 8), (210, 8), (604, 105), (650, 10))
WIDE_SPANS = ((584,125),(210,8))
MAX_SECONDS = 12


def approved():
    return all(os.getenv(key) == "YES" for key in APPROVALS)


def wide_approved(devices):
    return (os.getenv("RAKURS_WIDE_PAIRED_APPROVED")=="YES"
            and persistent_rtu.enabled
            and all(d["transport"]=="rtu_tcp" for d in devices))


def counter_pair_approved(devices):
    return (approved() and os.getenv("RAKURS_PAIRED_COUNTERS_APPROVED")=="YES"
            and wide_approved(devices) and len(devices)==2
            and all(counter_snapshot_approved(d) for d in devices))


def complete_report(report):
    layout=report.get("layout","legacy_v96")
    expected={"legacy_v96":8,"wide_v100":4}.get(layout)
    return (expected is not None and report["state"]=="complete"
            and report["attempted"]==report["saved"]==report["good"]==expected)


def pair_identity(devices):
    """Only the commissioned pair on one compatible gateway is eligible."""
    if len(devices) != 2:
        return None
    pair = sorted(devices, key=lambda d: d["id"])
    if [d["id"] for d in pair] != [1, 2]:
        return None
    if [int(d["slave_id"]) for d in pair] != [1, 2]:
        return None
    if len({(d["gateway_ip"], int(d["gateway_port"]), d["transport"]) for d in pair}) != 1:
        return None
    return tuple(identity(d) for d in pair)


def capture_paired_snapshot(db, devices, *, heartbeat=None, counters=False):
    """One bounded best-effort batch; abort on any failed read or admission.

    Persist every physical response (including a real timeout) individually.
    SQL failures propagate to the existing worker transport/reconnect logic.
    The 12-second admission budget includes configured network timeouts;
    it is not a hard timeout on SQL calls.
    """
    if not approved():
        return {"state": "not_approved", "attempted": 0, "saved": 0, "good": 0}
    expected = pair_identity(devices)
    if expected is None:
        return {"state": "not_a_pair", "attempted": 0, "saved": 0, "good": 0}
    wide=wide_approved(devices)
    if counters and not counter_pair_approved(devices):
        return {"state":"not_approved","attempted":0,"saved":0,"good":0,"layout":"counters_v100"}
    spans=(COUNTER_SNAPSHOT_SPAN,) if counters else WIDE_SPANS if wide else SPANS
    batch = ("v100c_" if counters else "v100p_" if wide else "v96p_") + secrets.token_hex(16)
    report = {"batch": batch, "state": "complete", "attempted": 0, "saved": 0, "good": 0,
              "layout":"counters_v100" if counters else "wide_v100" if wide else "legacy_v96"}
    deadline = monotonic() + MAX_SECONDS

    def current_pair():
        with db.cursor() as cur:
            cur.execute("SELECT enabled FROM rakurs_poll_settings WHERE id=1")
            switch = cur.fetchone()
        if not switch or not switch["enabled"] or not approved():
            return None, "disabled"
        fresh = ready_devices(db)
        if pair_identity(fresh) != expected or wide_approved(fresh)!=wide:
            return None, "configuration_changed"
        if counters and not counter_pair_approved(fresh):
            return None, "approval_revoked"
        return {d["id"]: d for d in fresh}, None

    def finish(state):
        report["state"] = state
        LOG.info("Paired physical snapshot %s", report)
        return report

    for address, count in spans:
        for did in (1, 2):
            fresh, state = current_pair()
            if state:
                return finish(state)
            if heartbeat is not None:
                heartbeat(did)
            # Recheck after heartbeat and before each individual request.
            fresh, state = current_pair()
            if state:
                return finish(state)
            device = fresh[did]
            if monotonic() + int(device["timeout_ms"]) / 1000 > deadline:
                return finish("deadline")
            if persistent_rtu.quarantined(device["transport"]):
                return finish("transport_deferred")
            report["attempted"] += 1
            try:
                options={"counter_snapshot":True} if counters else {}
                payload = poll_probe(dict(device, function_code=3,
                    register_address=address, register_count=count,
                    power_snapshot=(address, count) in POWER_SNAPSHOT_SPANS,
                    wide_snapshot=wide and (address,count) in WIDE_PAIRED_SPANS,**options))
                payload = dict(payload, ingest_source=SOURCE,
                               poll_uid=f'{batch}_{report["attempted"]:02d}')
                item = normalize(payload)
                if (item["device_key"] != device["device_key"]
                        or item["slave_id"] != int(device["slave_id"])
                        or len(item["frames"]) != 1 or item["fields"] or item["signals"]):
                    raise ValueError("Unexpected paired capture identity")
                frame = item["frames"][0]
                if (frame["function_code"], frame["start_address"], frame["requested_count"]) != (3, address, count):
                    raise ValueError("Unexpected paired capture range")
            except persistent_rtu.ProbeDeferred:
                report["attempted"] -= 1
                return finish("transport_deferred")
            except (OSError, ValueError, RuntimeError) as exc:
                LOG.warning("Paired read rejected device=%s address=%d error=%s",
                            did, address, type(exc).__name__)
                return finish("read_rejected")
            if capture_outbox.active is not None:
                receipt=capture_outbox.active.archive(db,payload,device,persist,
                    events=os.getenv("RAKURS_RAW_REGISTER_EVENTS_APPROVED")=="YES")
            elif os.getenv("RAKURS_RAW_REGISTER_EVENTS_APPROVED") == "YES":
                from .raw_register_events import persist_changes
                db.begin()
                try:
                    receipt = persist(db, payload, manage_transaction=False)
                    if receipt["status"] != "saved":
                        raise ValueError("Paired capture not saved")
                    persist_changes(db, did, item, receipt["poll_id"])
                    db.commit()
                except Exception:
                    db.rollback()
                    raise
            else:
                receipt = persist(db, payload)
            if receipt["status"] != "saved":
                return finish("archive_not_saved")
            report["saved"] += 1
            if frame["status"] != "ok" or item["quality"] != "good":
                return finish("partial")
            report["good"] += 1
    return finish("complete")
