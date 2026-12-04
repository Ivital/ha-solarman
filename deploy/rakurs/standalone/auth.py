"""Local Rakurs password login, cookie sessions and MySQL-backed rate limits.

Standalone authorization. NO Home Assistant dependency or access.
An administrator is provisioned offline; never seed a default credential.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import json
import os
import re
import secrets
import stat
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import abort, current_app, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from . import mfa

LOG = logging.getLogger("rakurs.auth")
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{3,64}$")
SESSION_SECONDS = 8 * 60 * 60
ADMIN_SESSION_SECONDS = 4 * 60 * 60
LOCKOUT_ATTEMPTS = 5
LOCKOUT_SECONDS = 15 * 60
DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(24), method="scrypt:32768:8:1")


def load_key() -> bytes | None:
    location = os.getenv("RAKURS_SESSION_SECRET_FILE")
    if not location:
        return None
    path = Path(location).expanduser()
    try:
        meta = path.stat()
        if not stat.S_ISREG(meta.st_mode) or (meta.st_mode & 0o077):
            raise ValueError("Session secret file must be mode 0600")
        if meta.st_uid != os.geteuid():
            raise ValueError("Session secret file has incorrect owner")
        secret = path.read_bytes().strip()
        if len(secret) < 32:
            raise ValueError("Session secret must be at least 32 bytes")
        return secret
    except (OSError, ValueError):
        LOG.error("Secure session secret missing or invalid; auth fails closed")
        return None


def _error_response():
    if request.path.startswith("/api/"):
        return jsonify({"error": "Потрібна авторизація"}), 401
    # Only these two fixed, local routes may be carried through login.
    if request.path in ("/deye", "/deye/modbus"):
        return redirect("/login?next=" + request.path, code=303)
    if request.path == "/" and request.args.get("demo") == "1":
        return redirect("/login?demo=1", code=303)
    return redirect("/login", code=303)


def _csrf():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def _csrf_valid():
    original = session.get("csrf", "")
    provided = request.form.get("csrf", "")
    return bool(original) and bool(provided) and hmac.compare_digest(original, provided)


def _attempt_key(kind, value):
    # Never store attacker supplied IP or login strings unbounded in the DB.
    return hashlib.sha256((kind + ":" + value).encode("utf-8")).hexdigest()


def _client_addr():
    # Nginx ALWAYS replaces X-Real-IP with its own TCP peer and proxies
    # only to loopback:8765. Ignore arbitrary X-Forwarded-For chains.
    import ipaddress
    candidate = request.headers.get("X-Real-IP", "")
    try:
        if request.remote_addr in ("127.0.0.1", "::1") and candidate:
            return str(ipaddress.ip_address(candidate))
    except ValueError:
        pass
    return request.remote_addr or "unknown"


def session_seconds(role):
    # Absolute lifetime, not refreshed by automatic monitoring requests.
    name, default = (("RAKURS_ADMIN_SESSION_SECONDS", ADMIN_SESSION_SECONDS)
                     if role == "admin" else ("RAKURS_VIEWER_SESSION_SECONDS", SESSION_SECONDS))
    try:
        return max(300, min(SESSION_SECONDS, int(os.environ.get(name, str(default)))))
    except ValueError:
        return default


def audit_event(event, outcome, *, user=None, reason=None, status=None, target=None):
    """Bounded JSON log for journald, without raw inputs, tokens or secrets."""
    account = user if user is not None else g.get("rakurs_user")
    record = {"event": event, "outcome": outcome,
              "at_utc": datetime.now(timezone.utc).isoformat()}
    if account:
        record["user_id"] = int(account["id"])
        if account.get("role") in {"admin", "viewer"}:
            record["role"] = account["role"]
    if reason is not None:
        record["reason"] = reason
    if status is not None:
        record["http_status"] = int(status)
    if target is not None:
        record["device_id"] = int(target)
    # Pseudonymize the trusted peer using the server-side session key.
    key = current_app.secret_key
    if key:
        if isinstance(key, str):
            key = key.encode("utf-8")
        record["source"] = hmac.new(key, ("audit-ip:"+_client_addr()).encode("utf-8"),
                                    hashlib.sha256).hexdigest()[:24]
    # WARNING ensures visibility in the default gunicorn/systemd log setup.
    LOG.warning("RAKURS_SECURITY_AUDIT %s", json.dumps(record, ensure_ascii=True,
                                                      separators=(",", ":")))


def init_auth(app, one, conn):
    secret = load_key()
    app.config.update(
        SECRET_KEY=secret,
        AUTH_READY=bool(secret),
        SESSION_COOKIE_NAME="rakurs_session",
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_REFRESH_EACH_REQUEST=False,
        PERMANENT_SESSION_LIFETIME=timedelta(seconds=SESSION_SECONDS),
        PREFERRED_URL_SCHEME="https",
    )

    @app.before_request
    def require_account():
        if request.endpoint == "static":
            return None
        if not app.config.get("AUTH_READY"):
            return jsonify({"error": "Rakurs не налаштовано: секрет сесії відсутній"}), 503
        if request.endpoint == "login":
            return None

        user_id = session.get("uid")
        authenticated_at = session.get("at")
        expected_version = session.get("ver")
        if not user_id or not authenticated_at or not expected_version:
            return _error_response()
        if not isinstance(authenticated_at, int) or (
            time.time() - authenticated_at > SESSION_SECONDS
            or authenticated_at > time.time() + 60
        ):
            audit_event("session_rejected", "denied", reason="expired_or_invalid_time")
            session.clear()
            return _error_response()
        user = one(
            "SELECT id, username, role, is_active, session_version "
            "FROM rakurs_users WHERE id=%s LIMIT 1", (user_id,)
        )
        if (user is None or not user["is_active"]
                or user["session_version"] != expected_version):
            audit_event("session_rejected", "denied", user=user, reason="revoked_or_inactive")
            session.clear()
            return _error_response()
        if time.time() - authenticated_at > session_seconds(user["role"]):
            audit_event("session_rejected", "denied", user=user, reason="role_lifetime")
            session.clear()
            return _error_response()
        if mfa.required() and user["role"] == "admin" and session.get("mfa") is not True:
            audit_event("session_rejected", "denied", user=user, reason="mfa_required")
            session.clear()
            return _error_response()
        g.rakurs_user = user
        return None

    @app.after_request
    def audit_admin_response(response):
        # Audit all attempts on the fixed mutating routes, including rejected
        # requests. Do not log bodies, query strings, paths or headers.
        actions = {"config_polling": "polling_change",
                   "config_create_device": "device_create",
                   "config_update_device": "device_update"}
        action = actions.get(request.endpoint)
        if action and request.method == "POST":
            status = response.status_code
            audit_event(action, "success" if 200 <= status < 300 else "denied" if status < 500 else "error",
                        status=status, target=(request.view_args or {}).get("device_id"))
        return response

    def blocked(keys):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        for key in keys:
            attempt = one(
                "SELECT failure_count, locked_until_utc "
                "FROM rakurs_login_attempts WHERE attempt_key=%s", (key,)
            )
            if attempt and attempt["locked_until_utc"] and attempt["locked_until_utc"] > now:
                return True
        return False

    def record_failure(keys):
        # Use database atomic upsert: throttling works with multiple workers.
        for key in keys:
            with conn().cursor() as cursor:
                cursor.execute(
                    "INSERT INTO rakurs_login_attempts "
                    "(attempt_key, failure_count, last_failed_at_utc, locked_until_utc) "
                    "VALUES (%s, 1, UTC_TIMESTAMP(6), NULL) "
                    "ON DUPLICATE KEY UPDATE "
                    "failure_count = IF(last_failed_at_utc < UTC_TIMESTAMP(6) "
                    "- INTERVAL 15 MINUTE, 1, failure_count + 1), "
                    "last_failed_at_utc = UTC_TIMESTAMP(6), "
                    "locked_until_utc = IF(failure_count >= 5, "
                    "UTC_TIMESTAMP(6) + INTERVAL 15 MINUTE, locked_until_utc)",
                    (key,),
                )

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "GET":
            next_path = request.args.get("next", "")
            next_path = next_path if next_path in ("/deye", "/deye/modbus") else ""
            if session.get("uid"):
                # The protected destination always revalidates the account and MFA.
                return redirect(next_path or "/", code=303)
            return render_template("login.html", csrf=_csrf(), error=None,
                                   next_path=next_path)

        next_path = request.form.get("next", "")
        next_path = next_path if next_path in ("/deye", "/deye/modbus") else ""
        if not _csrf_valid():
            abort(400)
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        code = request.form.get("mfa_code", "").strip()
        if len(username) > 64 or len(password) > 512 or len(code) > 64:
            abort(400)

        # Scope account lockout to the trusted TCP peer. An attacker on
        # another IP must not lock a victim's account globally.
        keys = (_attempt_key("login-source-v2", username.lower()+"\x00"+_client_addr()),)
        if blocked(keys):
            audit_event("login", "denied", reason="rate_limited", status=429)
            return render_template(
                "login.html", csrf=_csrf(), next_path=next_path,
                error="Тимчасове блокування після невдалих спроб. Спробуйте через 15 хвилин."
            ), 429

        user = None
        if USERNAME_PATTERN.fullmatch(username):
            user = one(
                "SELECT id, username, password_hash, is_active, session_version, role "
                "FROM rakurs_users WHERE username=%s LIMIT 1",
                (username,)
            )
        candidate_hash = user["password_hash"] if user else DUMMY_HASH
        valid = check_password_hash(candidate_hash, password)
        if not user or not user["is_active"] or not valid:
            record_failure(keys)
            audit_event("login", "denied", user=user, reason="credentials", status=401)
            return render_template(
                "login.html", csrf=_csrf(), next_path=next_path, error="Неправильний логін або пароль."
            ), 401

        mfa_verified = False
        if mfa.required():
            # A missing role or missing enrollment cannot bypass the policy.
            if user.get("role") not in {"admin", "viewer"}:
                abort(503)
            if user["role"] == "admin":
                if not mfa.verify(user["id"], code, one, conn):
                    record_failure(keys)
                    audit_event("login", "denied", user=user, reason="mfa", status=401)
                    return render_template("login.html", csrf=_csrf(), next_path=next_path,
                        error="Неправильні облікові дані або одноразовий код."), 401
                mfa_verified = True

        with conn().cursor() as cursor:
            cursor.execute(
                "UPDATE rakurs_users SET last_login_at_utc=UTC_TIMESTAMP(6) WHERE id=%s",
                (user["id"],)
            )
            cursor.execute(
                "UPDATE rakurs_login_attempts "
                "SET failure_count=0, locked_until_utc=NULL "
                "WHERE attempt_key=%s", keys
            )
        # Successful authentication rotates the signed browser session.
        session.clear()
        session.permanent = True
        session["uid"] = user["id"]
        session["ver"] = user["session_version"]
        session["at"] = int(time.time())
        session["mfa"] = mfa_verified
        session["csrf"] = secrets.token_urlsafe(32)
        audit_event("login", "success", user=user, reason="mfa" if mfa_verified else "password", status=303)
        return redirect(next_path or "/", code=303)

    @app.post("/logout")
    def logout():
        if not _csrf_valid():
            abort(400)
        # Revoke every cookie issued for this account version, including a
        # copied cookie. The conditional update avoids revoking a newer
        # version issued after another concurrent logout.
        with conn().cursor() as cursor:
            cursor.execute(
                "UPDATE rakurs_users SET session_version=session_version+1 "
                "WHERE id=%s AND session_version=%s",
                (g.rakurs_user["id"], g.rakurs_user["session_version"]),
            )
        # If the database update fails, return the error, not a false
        # successful logout; the user can retry after recovery.
        audit_event("session_revoke_all", "success", status=303)
        session.clear()
        return redirect("/login", code=303)

    @app.get("/api/v1/auth")
    def me():
        user = g.rakurs_user
        return jsonify({
            "authenticated": True,
            "username": user["username"],
            "role": user["role"],
            "mfa_required": mfa.required() and user["role"] == "admin",
            "mfa_verified": session.get("mfa") is True,
            "session_expires_at_utc": datetime.fromtimestamp(
                session["at"] + session_seconds(user["role"]), timezone.utc).isoformat(),
            "logout_revokes_all_sessions": True,
            "csrf": _csrf(),
        })

