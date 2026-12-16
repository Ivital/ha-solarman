"""Durable import queue primitives. No archive writes or worker process launches.

Use only with dedicated queue credentials. A single, externally fenced
worker must own execution; leases fence status updates, not SQL side effects.
"""
from contextlib import contextmanager
from datetime import date, datetime
import re
from secrets import token_hex
from zoneinfo import ZoneInfo

HASH = re.compile(r"[a-f0-9]{64}\Z")
ERROR = re.compile(r"[A-Z][A-Z0-9_]{0,63}\Z")
PHASES = ("audit", "apply", "verify", "plan_refresh")
SUBSYSTEMS = ("site", "energy", "mppt", "calendar", "site_calendar")
LEASE_SECONDS = 900
MAX_DAYS = 128


def digest(value):
    if not isinstance(value, str) or not HASH.fullmatch(value):
        raise ValueError("INVALID_HASH")
    return value


def error_code(value):
    if not isinstance(value, str) or not ERROR.fullmatch(value):
        raise ValueError("INVALID_ERROR_CODE")
    return value


def affected_days(values):
    if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= MAX_DAYS:
        raise ValueError("INVALID_DAYS")
    today = datetime.now(ZoneInfo("Europe/Kyiv")).date()
    if any(type(d) is not date or d > today for d in values):
        raise ValueError("INVALID_DAY")
    if list(values) != sorted(set(values)):
        raise ValueError("UNORDERED_OR_DUPLICATE_DAYS")
    return tuple(values)


def next_phase(phase, success, *, plan=None):
    """An ambiguous apply is always verified, never automatically reapplied."""
    if phase not in PHASES or type(success) is not bool:
        raise ValueError("INVALID_TRANSITION")
    if plan is not None:
        digest(plan)
        if phase != "audit" or not success:
            raise ValueError("UNEXPECTED_PLAN")
    if phase == "apply":
        return "verify", "queued"
    if not success:
        return phase, "failed"
    if phase == "audit":
        return ("approval", "waiting") if plan else ("verify", "queued")
    if phase == "verify":
        return "plan_refresh", "queued"
    return "refresh", "queued"


@contextmanager
def transaction(db):
    """Tuple cursor; no implicit retry or commit of caller-owned transaction."""
    db.begin()
    try:
        with db.cursor() as cur:
            yield cur
        db.commit()
    except BaseException:
        db.rollback()
        raise


def enqueue(db, batch, actor):
    batch = digest(batch)
    if type(actor) is not int or actor <= 0:
        raise ValueError("INVALID_ACTOR")
    with transaction(db) as cur:
        cur.execute("SELECT user_id FROM rakurs_import_batches WHERE sha256=%s FOR SHARE", (batch,))
        row = cur.fetchone()
        if row is None or row[0] != actor:
            raise ValueError("BATCH_NOT_OWNED")
        cur.execute("INSERT INTO rakurs_import_jobs "
                    "(batch_sha256,requested_by,phase,state,created_utc,updated_utc) "
                    "VALUES (%s,%s,'audit','queued',UTC_TIMESTAMP(6),UTC_TIMESTAMP(6)) "
                    "ON DUPLICATE KEY UPDATE batch_sha256=rakurs_import_jobs.batch_sha256",
                    (batch, actor))
        cur.execute("SELECT requested_by,phase,state FROM rakurs_import_jobs WHERE batch_sha256=%s", (batch,))
        owner, phase, state = cur.fetchone()
        if owner != actor:
            raise ValueError("JOB_NOT_OWNED")
        return phase, state


def approve(db, batch, actor, plan):
    batch, plan = digest(batch), digest(plan)
    if type(actor) is not int or actor <= 0:
        raise ValueError("INVALID_ACTOR")
    with transaction(db) as cur:
        cur.execute("UPDATE rakurs_import_jobs SET phase='apply',state='queued',"
                    "error_code=NULL,updated_utc=UTC_TIMESTAMP(6) "
                    "WHERE batch_sha256=%s AND requested_by=%s AND phase='approval' "
                    "AND state='waiting' AND plan_sha256=%s", (batch, actor, plan))
        if cur.rowcount != 1:
            raise ValueError("STALE_APPROVAL")


def claim(db):
    """Reclaim expired leases only after the executor has fenced old workers."""
    with transaction(db) as cur:
        cur.execute("SELECT batch_sha256,phase,state,plan_sha256 FROM rakurs_import_jobs "
                    "WHERE phase IN ('audit','apply','verify','plan_refresh') AND "
                    "(state='queued' OR (state='running' AND lease_until_utc<=UTC_TIMESTAMP(6))) "
                    "ORDER BY updated_utc,batch_sha256 LIMIT 1 FOR UPDATE SKIP LOCKED")
        row = cur.fetchone()
        if row is None:
            return None
        batch, phase, state, plan = row
        if state == "running" and phase == "apply":
            phase = "verify"
        token = token_hex(32)
        cur.execute("UPDATE rakurs_import_jobs SET phase=%s,state='running',lease_token=%s,"
                    "lease_until_utc=TIMESTAMPADD(SECOND,%s,UTC_TIMESTAMP(6)),"
                    "attempt=attempt+1,updated_utc=UTC_TIMESTAMP(6) WHERE batch_sha256=%s",
                    (phase, token, LEASE_SECONDS, batch))
        return batch, phase, plan, token


def finish(db, batch, phase, token, success, *, plan=None, error=None, days=None):
    batch, token = digest(batch), digest(token)
    new_phase, state = next_phase(phase, success, plan=plan)
    if (success and error is not None) or (not success and error is None):
        raise ValueError("INVALID_OUTCOME")
    if error is not None:
        error_code(error)
    if days is not None:
        if phase != "plan_refresh" or not success:
            raise ValueError("UNEXPECTED_DAYS")
        days = affected_days(days)
    elif phase == "plan_refresh" and success:
        raise ValueError("MISSING_DAYS")
    with transaction(db) as cur:
        cur.execute("UPDATE rakurs_import_jobs SET phase=%s,state=%s,lease_token=NULL,"
                    "lease_until_utc=NULL,plan_sha256=IF(%s='audit',%s,plan_sha256),"
                    "error_code=%s,updated_utc=UTC_TIMESTAMP(6) WHERE batch_sha256=%s "
                    "AND phase=%s AND state='running' AND lease_token=%s "
                    "AND lease_until_utc>UTC_TIMESTAMP(6)",
                    (new_phase, state, phase, plan, error, batch, phase, token))
        if cur.rowcount != 1:
            raise ValueError("STALE_LEASE")
        if days is not None:
            cur.executemany("INSERT INTO rakurs_import_job_steps "
                            "(batch_sha256,local_day,subsystem,state,updated_utc) "
                            "VALUES (%s,%s,%s,'queued',UTC_TIMESTAMP(6))",
                            [(batch, day, subsystem) for day in days for subsystem in SUBSYSTEMS])
            if cur.rowcount != len(days)*len(SUBSYSTEMS):
                raise ValueError("INCOMPLETE_STEP_PLAN")
    return new_phase, state


def claim_step(db, batch):
    batch = digest(batch)
    with transaction(db) as cur:
        cur.execute("SELECT phase,state FROM rakurs_import_jobs WHERE batch_sha256=%s FOR UPDATE", (batch,))
        if cur.fetchone() != ("refresh", "queued"):
            return None
        cur.execute("SELECT local_day,subsystem FROM rakurs_import_job_steps "
                    "WHERE batch_sha256=%s AND (state='queued' OR "
                    "(state='running' AND lease_until_utc<=UTC_TIMESTAMP(6))) "
                    "ORDER BY local_day,subsystem LIMIT 1 FOR UPDATE SKIP LOCKED", (batch,))
        row = cur.fetchone()
        if row is None:
            return None
        day, subsystem = row
        token = token_hex(32)
        cur.execute("UPDATE rakurs_import_job_steps SET state='running',lease_token=%s,"
                    "lease_until_utc=TIMESTAMPADD(SECOND,%s,UTC_TIMESTAMP(6)),"
                    "attempt=attempt+1,updated_utc=UTC_TIMESTAMP(6) "
                    "WHERE batch_sha256=%s AND local_day=%s AND subsystem=%s",
                    (token, LEASE_SECONDS, batch, day, subsystem))
        return day, subsystem, token


def finish_step(db, batch, day, subsystem, token, success, *, error=None):
    batch, token = digest(batch), digest(token)
    if type(day) is not date or subsystem not in SUBSYSTEMS or type(success) is not bool:
        raise ValueError("INVALID_STEP")
    if (success and error is not None) or (not success and error is None):
        raise ValueError("INVALID_OUTCOME")
    if error is not None:
        error_code(error)
    with transaction(db) as cur:
        cur.execute("SELECT phase,state FROM rakurs_import_jobs WHERE batch_sha256=%s FOR UPDATE", (batch,))
        if cur.fetchone() != ("refresh", "queued"):
            raise ValueError("JOB_NOT_REFRESHING")
        cur.execute("UPDATE rakurs_import_job_steps SET state=%s,lease_token=NULL,lease_until_utc=NULL,"
                    "error_code=%s,updated_utc=UTC_TIMESTAMP(6) "
                    "WHERE batch_sha256=%s AND local_day=%s AND subsystem=%s AND state='running' "
                    "AND lease_token=%s AND lease_until_utc>UTC_TIMESTAMP(6)",
                    ("done" if success else "failed", error, batch, day, subsystem, token))
        if cur.rowcount != 1:
            raise ValueError("STALE_STEP_LEASE")
        cur.execute("SELECT state,COUNT(*) FROM rakurs_import_job_steps WHERE batch_sha256=%s GROUP BY state", (batch,))
        counts = dict(cur.fetchall())
        if not counts.get("queued") and not counts.get("running"):
            complete = not counts.get("failed")
            cur.execute("UPDATE rakurs_import_jobs SET phase=%s,state=%s,updated_utc=UTC_TIMESTAMP(6) "
                        "WHERE batch_sha256=%s",
                        ("complete" if complete else "refresh", "done" if complete else "failed", batch))
            return "done" if complete else "failed"
        return "queued"


def retry(db, batch, actor):
    """Retry only failed read-only phases or failed derived steps.

    Never repeat an ambiguous primary write; its next phase stays verify.
    """
    batch = digest(batch)
    if type(actor) is not int or actor <= 0:
        raise ValueError("INVALID_ACTOR")
    with transaction(db) as cur:
        cur.execute("SELECT phase,state FROM rakurs_import_jobs WHERE batch_sha256=%s "
                    "AND requested_by=%s FOR UPDATE", (batch, actor))
        row = cur.fetchone()
        if row is None or row[1] != "failed":
            raise ValueError("JOB_NOT_RETRYABLE")
        phase = row[0]
        if phase == "refresh":
            cur.execute("UPDATE rakurs_import_job_steps SET state='queued',error_code=NULL,"
                        "updated_utc=UTC_TIMESTAMP(6) WHERE batch_sha256=%s AND state='failed'", (batch,))
            if not cur.rowcount:
                raise ValueError("NO_FAILED_STEPS")
        elif phase not in ("audit", "verify", "plan_refresh"):
            raise ValueError("JOB_NOT_RETRYABLE")
        cur.execute("UPDATE rakurs_import_jobs SET state='queued',error_code=NULL,"
                    "updated_utc=UTC_TIMESTAMP(6) WHERE batch_sha256=%s", (batch,))
        return phase
