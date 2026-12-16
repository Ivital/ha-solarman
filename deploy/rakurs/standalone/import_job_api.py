"""Admin-only owner-scoped queue API. No direct queue-table access."""
from contextlib import closing
from datetime import date, datetime
import hmac
import os
from pathlib import Path
import re
import stat

from flask import g, jsonify, request, session
import pymysql

from .mysql_transport import VerifiedTLSConnection, mysql_tls_options

HASH = re.compile(r"[a-f0-9]{64}\Z")
MAX_BODY = 1024
ERRORS = {
    "INVALID_REQUEST": (400, "Некоректні параметри завдання"),
    "BATCH_NOT_OWNED": (404, "Пакет не знайдено"),
    "JOB_NOT_OWNED": (404, "Завдання не знайдено"),
    "UNSUPPORTED_ARCHIVE": (422, "Для відновлення архіву потрібен пакет із доказами походження"),
    "STALE_APPROVAL": (409, "План змінився або вже підтверджений"),
    "JOB_NOT_RETRYABLE": (409, "Завдання не допускає повторної спроби"),
    "NO_FAILED_STEPS": (409, "Немає невдалих етапів"),
}


def connect():
    path = Path(os.environ.get("RAKURS_IMPORT_API_PASSWORD_FILE", "/etc/rakurs/import_api_password"))
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError("INVALID_CREDENTIAL")
    password = path.read_text().rstrip("\r\n")
    if not password or len(password) > 1024:
        raise PermissionError("INVALID_CREDENTIAL")
    return VerifiedTLSConnection(host="192.168.5.30", port=3306, database="rakurs",
        user="rakurs_import_api", password=password, charset="utf8mb4", autocommit=True,
        connect_timeout=4, read_timeout=10, write_timeout=10,
        cursorclass=pymysql.cursors.DictCursor, **mysql_tls_options(require_verified=True))


def call(db, procedure, args, expected):
    if procedure not in ("rakurs_import_job_read", "rakurs_import_job_mutate"):
        raise ValueError("UNKNOWN_PROCEDURE")
    with db.cursor() as cur:
        cur.callproc(procedure, args)
        result = []
        while True:
            if cur.description:
                result.append(list(cur.fetchall()))
            if not cur.nextset():
                break
    if len(result) != expected:
        raise RuntimeError("INVALID_PROCEDURE_RESPONSE")
    return result


def serialize(row):
    return {k: (v.isoformat()+"Z" if isinstance(v, datetime) else v.isoformat()
                 if isinstance(v, date) else v) for k,v in row.items()}


def failure(exc):
    if isinstance(exc, pymysql.MySQLError) and len(exc.args) >= 2 and exc.args[0] == 1644:
        match = ERRORS.get(exc.args[1])
        if match:
            status, message = match
            return jsonify(error=message, code=exc.args[1]), status
    return jsonify(error="Черга імпорту недоступна", code="QUEUE_UNAVAILABLE"), 503


def actor():
    user = g.get("rakurs_user") or {}
    value = user.get("id")
    if user.get("role") != "admin" or type(value) is not int or value <= 0:
        return None
    return value


def csrf_valid():
    token, supplied = session.get("csrf", ""), request.headers.get("X-CSRF-Token", "")
    return (isinstance(token, str) and bool(token) and token.isascii()
            and supplied.isascii() and hmac.compare_digest(token, supplied))


def register(app, *, connect_fn=connect):
    from .auth import audit_event

    @app.get("/api/v1/import-jobs")
    @app.get("/api/v1/import-jobs/<batch>")
    def import_job_read(batch=None):
        uid = actor()
        if uid is None:
            return jsonify(error="Тільки адміністратор RAKURS"), 403
        after = request.args.get("after", "0")
        if (batch is not None and not HASH.fullmatch(batch) or
                not re.fullmatch(r"[0-9]{1,20}", after) or int(after) >= 2**64
                or (batch is None and after != "0")):
            return jsonify(error="Некоректний ідентифікатор"), 400
        try:
            with closing(connect_fn()) as db:
                jobs, steps, events = call(db, "rakurs_import_job_read", (uid, batch, int(after)), 3)
            if batch is not None and not jobs:
                return jsonify(error="Завдання не знайдено"), 404
            if batch is None:
                return jsonify(jobs=[serialize(r) for r in jobs])
            return jsonify(job=serialize(jobs[0]), steps=[serialize(r) for r in steps],
                           events=[serialize(r) for r in events[:100]],
                           next_after=events[99]["id"] if len(events)>100 else None)
        except Exception as exc:
            return failure(exc)

    @app.post("/api/v1/import-jobs/<batch>/<action>")
    def import_job_mutate(batch, action):
        uid = actor()
        if uid is None or not csrf_valid():
            return jsonify(error="Недостатньо прав або недійсний CSRF"), 403
        if not HASH.fullmatch(batch) or action not in ("enqueue", "approve", "retry"):
            return jsonify(error="Некоректна операція"), 400
        if request.content_length is None or request.content_length > MAX_BODY:
            return jsonify(error="Некоректний розмір запиту"), 400
        request.max_content_length = MAX_BODY
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="Очікується JSON"), 400
        plan = body.get("plan_sha256")
        if action == "approve":
            if set(body) != {"plan_sha256"} or not isinstance(plan, str) or not HASH.fullmatch(plan):
                return jsonify(error="Потрібен SHA-256 погодженого плану"), 400
        elif body:
            return jsonify(error="Зайві параметри"), 400
        try:
            with closing(connect_fn()) as db:
                (jobs,) = call(db, "rakurs_import_job_mutate", (uid, batch, action, plan), 1)
            if len(jobs) != 1 or jobs[0]["batch_sha256"] != batch:
                raise RuntimeError("INVALID_PROCEDURE_RESPONSE")
            return jsonify(job=serialize(jobs[0])), 202
        except Exception as exc:
            return failure(exc)

    @app.after_request
    def import_job_audit(response):
        if request.endpoint in {"import_job_read", "import_job_mutate"}:
            response.headers["Cache-Control"] = "no-store"
            if request.method == "POST":
                status = response.status_code
                audit_event("import_job_mutate", "success" if 200 <= status < 300 else
                            "denied" if status < 500 else "error", status=status)
        return response
