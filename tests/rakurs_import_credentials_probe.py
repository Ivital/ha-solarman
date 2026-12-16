"""Read-only live credential acceptance, invoked under the exact service UID."""
import re
import sys
from contextlib import closing

import pymysql

HOST = "192.168.5.31"
JOB = "rakurs.rakurs_import_jobs"
STEP = "rakurs.rakurs_import_job_steps"
COMMON = {"*.*": {"USAGE": None}}
JOB_UPDATE = "phase,state,plan_sha256,lease_token,lease_until_utc,attempt,error_code,updated_utc"
STEP_UPDATE = "state,lease_token,lease_until_utc,attempt,error_code,updated_utc"
STEP_INSERT = "batch_sha256,local_day,subsystem,state,updated_utc"
JOB_READ = "batch_sha256,phase,state,plan_sha256,lease_token,lease_until_utc"
STEP_READ = "batch_sha256,local_day,subsystem,state,lease_token,lease_until_utc"


def columns(s):
    return frozenset(s.split(","))


EXPECTED = {
    "worker": COMMON | {
        JOB: {"SELECT": None, "UPDATE": columns(JOB_UPDATE)},
        STEP: {"SELECT": None, "INSERT": columns(STEP_INSERT), "UPDATE": columns(STEP_UPDATE)}},
    "dispatch": COMMON | {
        JOB: {"SELECT": columns(JOB_READ)}, STEP: {"SELECT": columns(STEP_READ)}},
    "api": COMMON | {
        "PROCEDURE rakurs.rakurs_import_job_mutate": {"EXECUTE": None},
        "PROCEDURE rakurs.rakurs_import_job_read": {"EXECUTE": None}},
}


def grants(lines, user):
    result = {}
    for line in lines:
        # Reject role grants, grant option, wildcard table privileges or unexpected syntax.
        match = re.fullmatch(r"GRANT (.+) ON (.+) TO (.+)", line)
        if not match:
            raise ValueError("UNEXPECTED_GRANT")
        privileges, obj, recipient = match.groups()
        if recipient.replace("`", "").replace("'", "") != user+"@"+HOST:
            raise ValueError("UNEXPECTED_GRANTEE")
        obj = obj.replace("`", "")
        parsed = result.setdefault(obj, {})
        for item in re.split(r",\s*(?![^()]*\))", privileges):
            part = re.fullmatch(r"([A-Z ]+?)(?:\s*\(([^()]+)\))?", item.strip())
            if not part:
                raise ValueError("UNEXPECTED_PRIVILEGE")
            privilege, cols = part.groups()
            if privilege in parsed:
                raise ValueError("DUPLICATE_PRIVILEGE")
            parsed[privilege] = (None if cols is None else
                frozenset(c.strip().replace("`", "") for c in cols.split(",")))
    return result


def verify(db, mode):
    user = "rakurs_import_"+mode
    with db.cursor(pymysql.cursors.Cursor) as cur:
        cur.execute("SELECT CURRENT_USER(),CURRENT_ROLE()")
        if cur.fetchone() != (user+"@"+HOST, "NONE"):
            raise ValueError("ACCOUNT_OR_ROLE_MISMATCH")
        cur.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
        row = cur.fetchone()
        if row is None or not row[1]:
            raise ValueError("TLS_NOT_ACTIVE")
        cur.execute("SHOW GRANTS FOR CURRENT_USER()")
        if grants([r[0] for r in cur.fetchall()], user) != EXPECTED[mode]:
            raise ValueError("EXACT_GRANTS_MISMATCH")
        if mode != "api":
            cur.execute("SELECT batch_sha256,phase,state,lease_token FROM rakurs_import_jobs LIMIT 0")
            cur.execute("SELECT batch_sha256,local_day,subsystem,state,lease_token FROM rakurs_import_job_steps LIMIT 0")
    if mode == "api":
        from standalone.import_job_api import call
        rows = call(db, "rakurs_import_job_read", (18446744073709551615, None, 0), 3)
        if len(rows)!=3:
            raise ValueError("INVALID_API_RESPONSE")


def main():
    mode = sys.argv[1]
    if mode == "worker":
        from standalone.import_worker_service import connect
    elif mode == "dispatch":
        from standalone.import_dispatch import connect
    elif mode == "api":
        from standalone.import_job_api import connect
    else:
        raise ValueError("INVALID_MODE")
    with closing(connect()) as db:
        verify(db, mode)
    print("IMPORT_CREDENTIAL_"+mode.upper()+"=PASS")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # No raw database errors, grants or secrets in logs.
        print("IMPORT_CREDENTIAL=FAIL")
        raise SystemExit(1)
