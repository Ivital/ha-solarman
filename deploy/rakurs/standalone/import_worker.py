"""Single-executor import job orchestration, independent of HTTP and credentials.

The caller must hold an OS execution lock and fence previous subprocesses
before claiming expired leases. The backend is an explicitly provisioned
privilege boundary, not a web-provided command. No implicit archive writes.
"""
from datetime import date
import json
import re

from . import import_jobs as queue

MAX_RESULT = 65536


def markers(output):
    if not isinstance(output, str) or len(output.encode("utf-8")) > MAX_RESULT:
        raise ValueError("INVALID_BACKEND_RESULT")
    result = {}
    for line in output.splitlines():
        key, sep, value = line.partition("=")
        if not sep or key not in ("ARCHIVE_KEYS", "ARCHIVE_WRITES", "ARCHIVE_COMPLETE",
                                   "PLAN_SHA256", "AFFECTED_DAYS", "DECODER_DIRECT_INSERT"):
            continue
        if key in result:
            raise ValueError("DUPLICATE_BACKEND_MARKER")
        result[key] = value
    return result


def audit_result(output):
    result = markers(output)
    if result.get("ARCHIVE_WRITES") != "0":
        raise ValueError("AUDIT_WRITE_GUARD")
    states = json.loads(result["ARCHIVE_KEYS"])
    if (not isinstance(states, dict) or not states or
            set(states) - {"present", "vacant"} or
            any(type(v) is not int or v <= 0 for v in states.values()) or
            sum(states.values()) > 1000):
        raise ValueError("INVALID_ARCHIVE_STATE")
    if states.get("vacant"):
        if result.get("DECODER_DIRECT_INSERT") != "PASS" or "ARCHIVE_COMPLETE" in result:
            raise ValueError("AUDIT_NOT_APPLICABLE")
        return queue.digest(result.get("PLAN_SHA256"))
    if result.get("ARCHIVE_COMPLETE") != "PASS" or "PLAN_SHA256" in result:
        raise ValueError("AUDIT_INCOMPLETE")
    return None


def verify_result(output):
    result = markers(output)
    if audit_result(output) is not None:
        raise ValueError("VERIFY_INCOMPLETE")
    days = json.loads(result["AFFECTED_DAYS"])
    if not isinstance(days, list) or any(not isinstance(d, str) for d in days):
        raise ValueError("INVALID_DAYS")
    parsed = [date.fromisoformat(d) for d in days]
    if [d.isoformat() for d in parsed] != days:
        raise ValueError("INVALID_DAYS")
    return queue.affected_days(parsed)


def stage_result(output, day, subsystem):
    if (not isinstance(output, str) or len(output.encode("utf-8")) > MAX_RESULT or
            type(day) is not date or subsystem not in queue.SUBSYSTEMS):
        raise ValueError("INVALID_STAGE_RESULT")
    rows = [json.loads(line) for line in output.splitlines() if line.strip()]
    if not rows:
        raise ValueError("EMPTY_STAGE_RESULT")
    r = rows[-1]
    stamp = day.isoformat()
    if subsystem in ("site", "energy"):
        key = "days" if subsystem == "site" else "requested_days"
        if r[key] != [stamp] or r["check_only"] is not False:
            raise ValueError("WRONG_STAGE_SCOPE")
        if subsystem == "energy" and r.get("state") != "available":
            raise ValueError("ENERGY_UNAVAILABLE")
        store = r["store"]
        counts = [store[k] for k in ("inserted", "updated", "unchanged", "older_skipped")]
        if any(type(v) is not int or v < 0 for v in counts) or sum(counts[:3]) != 1 or counts[3]:
            raise ValueError("STAGE_NOT_STORED")
    elif subsystem == "mppt":
        if (not isinstance(r, list) or len(r) != 1 or r[0]["date"] != stamp or
                r[0]["state"] not in ("inserted", "updated", "unchanged")):
            raise ValueError("MPPT_NOT_STORED")
    else:
        key = "site_calendar_days_stored" if subsystem == "site_calendar" else "calendar_days_stored"
        detail_key = "site_calendar_day" if subsystem == "site_calendar" else "calendar_day"
        details = [item for item in rows[:-1] if isinstance(item, dict) and detail_key in item]
        if (type(r[key]) is not int or r[key] != 1 or r["failed_days"] != [] or
                len(details) != 1 or details[0][detail_key] != stamp or details[0]["stored"] is not True):
            raise ValueError("CALENDAR_NOT_STORED")


def next_refresh_batch(db):
    with queue.transaction(db) as cur:
        cur.execute("SELECT j.batch_sha256 FROM rakurs_import_jobs j "
                    "WHERE j.phase='refresh' AND j.state='queued' AND EXISTS "
                    "(SELECT 1 FROM rakurs_import_job_steps s WHERE s.batch_sha256=j.batch_sha256 "
                    "AND (s.state='queued' OR (s.state='running' AND "
                    "s.lease_until_utc<=UTC_TIMESTAMP(6)))) "
                    "ORDER BY j.updated_utc,j.batch_sha256 LIMIT 1")
        row = cur.fetchone()
        return row[0] if row else None


def run_once(db, backend):
    """At most one job phase or derived step. Never auto-reapply.

    backend.archive(mode,batch,plan=None,*,token) returns verified tool stdout on
    successful execution; backend.derived(batch,day,subsystem,*,token) returns
    the corresponding worker's JSON stdout. Nonzero exit raises.
    """
    claimed = queue.claim(db)
    if claimed:
        batch, phase, plan, token = claimed
        success, error, outcome = False, "BACKEND_FAILED", {}
        try:
            if phase == "audit":
                outcome["plan"] = audit_result(backend.archive("audit", batch, token=token))
            elif phase == "apply":
                queue.digest(plan)
                # Even a successful apply is followed by an independent verify.
                backend.archive("apply", batch, plan, token=token)
            elif phase in ("verify", "plan_refresh"):
                days = verify_result(backend.archive("verify", batch, token=token))
                if phase == "plan_refresh":
                    outcome["days"] = days
            else:
                raise ValueError("UNEXPECTED_PHASE")
            success, error = True, None
        except Exception:
            # Persist only a fixed code, never raw stdout, secrets or payloads.
            outcome = {}
        queue.finish(db, batch, phase, token, success, error=error, **outcome)
        return True
    batch = next_refresh_batch(db)
    if batch is None:
        return False
    step = queue.claim_step(db, batch)
    if step is None:
        return False
    day, subsystem, token = step
    success, error = False, "DERIVED_FAILED"
    try:
        stage_result(backend.derived(batch, day, subsystem, token=token), day, subsystem)
        success, error = True, None
    except Exception:
        pass
    queue.finish_step(db, batch, day, subsystem, token, success, error=error)
    return True
