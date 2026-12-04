"""Opt-in administrator TOTP. Provisioning and recovery are offline."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import stat
import time
from pathlib import Path

from cryptography.fernet import Fernet


def required():
    value = os.environ.get("RAKURS_ADMIN_MFA_REQUIRED", "0")
    if value not in {"0", "1"}:
        raise RuntimeError("Invalid RAKURS_ADMIN_MFA_REQUIRED")
    return value == "1"


def cipher():
    path = os.environ.get("RAKURS_MFA_KEY_FILE", "")
    if not path:
        raise RuntimeError("MFA encryption key required")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
                raise ValueError("Unsafe MFA key file")
            return Fernet(source.read(128).strip())
    except (OSError, ValueError) as exc:
        raise RuntimeError("MFA encryption key unavailable") from exc


def totp(secret, step):
    digest = hmac.new(secret, step.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 15
    value = int.from_bytes(digest[offset:offset+4], "big") & 0x7fffffff
    return f"{value % 1000000:06d}"


def matching_step(secret, code, now):
    if not re.fullmatch(r"[0-9]{6}", code):
        return None
    step = int(now) // 30
    matches = [s for s in range(max(0, step-1), step+2)
               if hmac.compare_digest(totp(secret, s), code)]
    return max(matches) if matches else None


def recovery_digest(code):
    if not re.fullmatch(r"[0-9a-fA-F]{32}", code):
        return None
    return hashlib.sha256(code.lower().encode("ascii")).hexdigest()


def verify(user_id, code, one, conn, *, now=None):
    """Atomic compare-and-set for TOTP and one-time recovery codes."""
    enrollment = one("SELECT secret_ciphertext FROM rakurs_user_mfa WHERE user_id=%s", (user_id,))
    if not enrollment:
        return False
    if len(code) > 64:
        return False
    digest = recovery_digest(code)
    if digest is not None:
        with conn().cursor() as cur:
            cur.execute("UPDATE rakurs_mfa_recovery SET consumed_at_utc=UTC_TIMESTAMP(6) "
                        "WHERE user_id=%s AND code_hash=%s AND consumed_at_utc IS NULL",
                        (user_id, digest))
            return cur.rowcount == 1
    secret = cipher().decrypt(enrollment["secret_ciphertext"])
    step = matching_step(secret, code, time.time() if now is None else now)
    if step is None:
        return False
    with conn().cursor() as cur:
        cur.execute("UPDATE rakurs_user_mfa SET last_used_step=%s "
                    "WHERE user_id=%s AND (last_used_step IS NULL OR last_used_step<%s)",
                    (step, user_id, step))
        return cur.rowcount == 1
