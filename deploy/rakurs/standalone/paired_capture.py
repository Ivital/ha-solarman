"""Opt-in sequential paired physical snapshots, before the normal sweep.

No additional worker, sockets in parallel, writes to equipment, decoded
values or dashboard source changes. Existing per-device scans are retained.
An explicit batch UID links independently archived responses; a partial
batch is never represented as a complete or simultaneous measurement.
"""
import logging
import os
import re
import secrets
from datetime import datetime, timezone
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
PHASE_Q_SPAN = (708, 8)  # already commissioned FC03 range; independent of paired batch
PHASE_Q_MAX_SKEW = 5.0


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


def capture_paired_snapshot(db, devices, *, heartbeat=None, counters=False, hour_boundary=None,
                            phase_q_deadline=None):
    """One bounded best-effort batch; abort on any failed read or admission.

    Persist every physical response (including a real timeout) individually.
    SQL failures propagate to the existing worker transport/reconnect logic.
    The 12-second admission budget includes configured network timeouts;
    it is not a hard timeout on SQL calls.
    """
    if hour_boundary is not None:
        if (not counters or not isinstance(hour_boundary,datetime)
                or hour_boundary.tzinfo != timezone.utc
                or hour_boundary.minute or hour_boundary.second or hour_boundary.microsecond
                or os.getenv("RAKURS_HOURLY_COUNTERS_APPROVED")!="YES"):
            raise ValueError("Invalid or unapproved hourly counter boundary")
    if not approved():
        return {"state": "not_approved", "attempted": 0, "saved": 0, "good": 0}
    expected = pair_identity(devices)
    if expected is None:
        return {"state": "not_a_pair", "attempted": 0, "saved": 0, "good": 0}
    wide=wide_approved(devices)
    if counters and not counter_pair_approved(devices):
        return {"state":"not_approved","attempted":0,"saved":0,"good":0,"layout":"counters_v100"}
    spans=(COUNTER_SNAPSHOT_SPAN,) if counters else WIDE_SPANS if wide else SPANS
    batch = (("v200h_"+hour_boundary.strftime("%Y%m%d%H")+"_") if hour_boundary is not None else
             ("v100c_" if counters else "v100p_" if wide else "v96p_")) + secrets.token_hex(16)
    report = {"batch": batch, "state": "complete", "attempted": 0, "saved": 0, "good": 0,
              "layout":"counters_v100" if counters else "wide_v100" if wide else "legacy_v96"}
    deadline = monotonic() + MAX_SECONDS
    # Only the fast scheduler supplies an optional budget. Never extend the
    # four archived wide_v100 responses, counter layout, or existing deadline.
    phase_q = wide and not counters and phase_q_deadline is not None
    power_started = {}

    def current_pair():
        with db.cursor() as cur:
            cur.execute("SELECT enabled FROM rakurs_poll_settings WHERE id=1")
            switch = cur.fetchone()
        if not switch or not switch["enabled"] or not approved():
            return None, "disabled"
        fresh = ready_devices(db)
        if pair_identity(fresh) != expected or wide_approved(fresh)!=wide:
            return None, "configuration_changed"
        if hour_boundary is not None and os.getenv("RAKURS_HOURLY_COUNTERS_APPROVED")!="YES":
            return None, "approval_revoked"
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
            if hour_boundary is not None:
                age=(datetime.now(timezone.utc)-hour_boundary).total_seconds()
                if not 0<=age<30:
                    return finish("hour_window_expired")
            if monotonic() + int(device["timeout_ms"]) / 1000 > deadline:
                return finish("deadline")
            if persistent_rtu.quarantined(device["transport"]):
                return finish("transport_deferred")
            report["attempted"] += 1
            try:
                if wide and not counters and (address, count)==WIDE_SPANS[0]:
                    power_started[did]=monotonic()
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
    # These requests have their own physical UIDs and report; their outcome
    # must not redefine the completed power/BMS batch or its credits.
    if wide and not counters and len(power_started)==2:
        report["power_started"]=dict(power_started)
    if phase_q:
        report["phase_q"]=capture_phase_q_companions(
            db,devices,batch=batch,power_started=power_started,
            deadline=min(deadline,phase_q_deadline),heartbeat=heartbeat)
    return finish("complete")

# Existing short, commissioned FC03 reads cover all thirteen identity words.
# Keep these outside physical power batch UIDs; they are distinct observations.
IDENTITY_SPANS = ((0,8),(11,8),(19,4))
# Diagnostics treat identity as fresh for 300 s; it changes only on firmware replacement.
IDENTITY_REFRESH_SECONDS = 180
IDENTITY_ORDER = tuple((did,a,n) for a,n in IDENTITY_SPANS for did in (1,2))


def capture_identity_span(db, devices, slot, address, count, *, heartbeat=None):
    """One archived read on the existing owner socket, with fresh admission."""
    if (slot,address,count) not in IDENTITY_ORDER:
        raise ValueError("Invalid identity refresh span")
    return _capture_single_span(db,devices,slot,address,count,heartbeat=heartbeat)


def capture_recovery_span(db,devices,slot,*,heartbeat=None):
    """One independent wide power read, never a paired batch or credit."""
    if slot not in (1,2):
        raise ValueError("Invalid recovery slot")
    return _capture_single_span(db,devices,slot,584,125,heartbeat=heartbeat,recovery=True)


def capture_phase_q_span(db,devices,slot,*,batch,deadline,start_deadline,heartbeat=None):
    """One short FC03 companion on the existing owner socket, no retry/credit."""
    if slot not in (1,2) or not re.fullmatch(r"v100p_[0-9a-f]{32}",batch):
        raise ValueError("Invalid phase Q source")
    now=monotonic()
    if now>=start_deadline:
        return "skew_deadline"
    if now>=deadline:
        return "deadline"
    # Distinct prefix keeps old v100p batch readers completely unchanged.
    uid=f"v100q_{batch[6:]}_{slot:02d}"
    return _capture_single_span(db,devices,slot,*PHASE_Q_SPAN,heartbeat=heartbeat,
                                deadline=deadline,start_deadline=start_deadline,poll_uid=uid)


def capture_phase_q_companions(db,devices,*,batch,power_started,deadline,slots=(1,2),heartbeat=None):
    """Capture bounded FC03 phase-Q companions for eligible slots after core capture."""
    phase_q={}
    for did in slots:
        # The archive timestamp denotes request start, not completion.
        # Do not subtract a full transport timeout from the allowed
        # timestamp skew. Reserve it against the separate scheduler
        # completion budget, keeping both limits independently strict.
        phase_q[did]=capture_phase_q_span(
            db,devices,did,batch=batch,deadline=deadline,
            start_deadline=power_started[did]+PHASE_Q_MAX_SKEW,heartbeat=heartbeat)
    return phase_q


def _capture_single_span(db,devices,slot,address,count,*,heartbeat=None,recovery=False,
                         deadline=None,start_deadline=None,poll_uid=None):
    expected=pair_identity(devices)
    if expected is None or not approved() or not wide_approved(devices):
        return "not_approved"

    def current():
        with db.cursor() as cur:
            cur.execute("SELECT enabled FROM rakurs_poll_settings WHERE id=1")
            switch=cur.fetchone()
        if not switch or not switch["enabled"] or not approved():
            return None
        fresh=ready_devices(db)
        if pair_identity(fresh)!=expected or not wide_approved(fresh):
            return None
        return next(d for d in fresh if d["id"]==slot)

    device=current()
    if device is None:
        return "admission_changed"
    if heartbeat is not None:
        heartbeat(slot)
    device=current()
    if device is None:
        return "admission_changed"
    if persistent_rtu.quarantined(device["transport"]):
        return "transport_deferred"
    # Recheck after admission and heartbeat. The clock for the request
    # start (the archived observation timestamp) is distinct from the
    # completion budget, which still reserves the full configured timeout.
    if start_deadline is not None or deadline is not None:
        now=monotonic()
        if start_deadline is not None and now>=start_deadline:
            return "skew_deadline"
        if deadline is not None and now+int(device["timeout_ms"])/1000>deadline:
            return "deadline"
    label="Recovery" if recovery else "Phase Q" if (address,count)==PHASE_Q_SPAN else "Identity refresh"
    try:
        options={"wide_snapshot":True} if recovery else {}
        payload=poll_probe(dict(device,function_code=3,register_address=address,
                                register_count=count,**options))
        payload=dict(payload,ingest_source=SOURCE)
        if poll_uid is not None:
            payload["poll_uid"]=poll_uid
        item=normalize(payload)
        if (item["device_key"]!=device["device_key"] or item["slave_id"]!=int(device["slave_id"])
                or len(item["frames"])!=1 or item["fields"] or item["signals"]):
            raise ValueError("Unexpected independent capture source")
        frame=item["frames"][0]
        if (frame["function_code"],frame["start_address"],frame["requested_count"])!=(3,address,count):
            raise ValueError("Unexpected independent capture span")
    except persistent_rtu.ProbeDeferred:
        return "transport_deferred"
    except (OSError,ValueError,RuntimeError) as exc:
        LOG.warning("%s read rejected slot=%s address=%s error=%s",label,slot,address,type(exc).__name__)
        return "read_rejected"
    if capture_outbox.active is not None:
        receipt=capture_outbox.active.archive(db,payload,device,persist,
            events=os.getenv("RAKURS_RAW_REGISTER_EVENTS_APPROVED")=="YES")
    elif os.getenv("RAKURS_RAW_REGISTER_EVENTS_APPROVED")=="YES":
        from .raw_register_events import persist_changes
        db.begin()
        try:
            receipt=persist(db,payload,manage_transaction=False)
            if receipt["status"]!="saved":
                raise ValueError("Independent capture not saved")
            persist_changes(db,slot,item,receipt["poll_id"])
            db.commit()
        except Exception:
            db.rollback()
            raise
    else:
        receipt=persist(db,payload)
    if receipt["status"]!="saved":
        return "archive_not_saved"
    return "saved" if frame["status"]=="ok" and item["quality"]=="good" else "partial"


class IdentityRefreshScheduler:
    """Independent fair lane: one read per opportunity, no burst or replay.

    Target each span every IDENTITY_REFRESH_SECONDS, retry failures after 30 seconds.
    The global 15 second spacing preserves power/background opportunities.
    No freshness credit is granted before successful archival.
    """
    def __init__(self):
        self.pair=None
        self.due={}
        self.next_due=0.0
        self.cursor=0

    def reset(self):
        self.pair=None
        self.due={}
        self.next_due=0.0
        self.cursor=0

    def tick(self,db,*,heartbeat=None):
        now=monotonic()
        if now<self.next_due or not approved() or not persistent_rtu.enabled or persistent_rtu.quarantined():
            return
        devices=ready_devices(db)
        pair=pair_identity(devices)
        if pair is None or not wide_approved(devices):
            self.reset()
            return
        if pair!=self.pair:
            self.reset()
            self.pair=pair
        for offset in range(len(IDENTITY_ORDER)):
            index=(self.cursor+offset)%len(IDENTITY_ORDER)
            key=IDENTITY_ORDER[index]
            if now<self.due.get(key,0):
                continue
            self.cursor=(index+1)%len(IDENTITY_ORDER)
            # Advance even on failure, so a failing first slave cannot
            # monopolize identity refresh for the other slave.
            self.next_due=now+15
            state=capture_identity_span(db,devices,*key,heartbeat=heartbeat)
            self.due[key]=now+(IDENTITY_REFRESH_SECONDS if state=="saved" else 30)
            LOG.info("Identity refresh slot=%s address=%s count=%s state=%s",*key,state)
            return
