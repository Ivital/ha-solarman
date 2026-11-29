"""Verified MySQL TLS transport; deliberately no silent SSL downgrade.

Existing web deployments without a CA can continue in their PRE-EXISTING
LAN plaintext mode temporarily, but no real capture ingest may be enabled
until a trusted CA has been deployed and verified against the server identity.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat
import ssl

import pymysql
from pymysql.constants import CLIENT


def mysql_tls_options(*, require_verified: bool = False) -> dict:
    policy = os.environ.get("RAKURS_MYSQL_REQUIRE_TLS", "0").strip()
    if policy not in {"0", "1"}:
        raise RuntimeError("Invalid MySQL TLS requirement; use 0 or 1")
    require_verified = require_verified or policy == "1"
    location = os.environ.get("RAKURS_MYSQL_CA_FILE", "").strip()
    if not location:
        if require_verified:
            raise RuntimeError(
                "Verified MySQL CA required by transport policy; "
                "refusing unencrypted credentials or telemetry"
            )
        return {"ssl_disabled": True}
    path = Path(location)
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022:
            raise ValueError("CA must be a regular non-writable file")
        if not path.read_bytes().startswith(b"-----BEGIN CERTIFICATE-----"):
            raise ValueError("CA file is not a PEM certificate")
    except (OSError, ValueError) as exc:
        raise RuntimeError("Unsafe or missing MySQL trust anchor") from exc
    return {
        "ssl_ca": str(path),
        "ssl_verify_cert": True,
        "ssl_verify_identity": True,
    }


class VerifiedTLSConnection(pymysql.connections.Connection):
    """Reject servers without CLIENT_SSL before sending authentication.

    PyMySQL's authentication hook is covered by a real-server regression
    test. A configured CA must never permit a plaintext fallback.
    """
    def _request_authentication(self):
        if not self.ssl or not (self.server_capabilities & CLIENT.SSL):
            raise pymysql.err.OperationalError(2026, "MySQL TLS required; server did not offer SSL")
        super()._request_authentication()
        if not isinstance(self._sock, ssl.SSLSocket) or not self._sock.cipher():
            raise pymysql.err.OperationalError(2026, "MySQL verified TLS session required")


def mysql_connect(**kwargs):
    """Use the strict handshake only when certificate verification is enabled."""
    options = mysql_tls_options()
    if "ssl_ca" in options:
        return VerifiedTLSConnection(**kwargs, **options)
    return pymysql.connect(**kwargs, **options)


def mysql_transport_state() -> str:
    return ("TLS_VERIFY_IDENTITY" if os.environ.get("RAKURS_MYSQL_CA_FILE", "").strip()
            else "LAN_PLAINTEXT_LEGACY_REQUIRES_MIGRATION")
