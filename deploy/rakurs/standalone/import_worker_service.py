"""One bounded queue tick; transport is a root-owned Unix socket.

The dispatch broker must authenticate the peer, enforce a single active
execution, validate all operations, fence old subprocesses, and never
execute paths or shell text supplied by this client. Not an installer.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import socket
import struct
import fcntl

from . import import_jobs as queue, import_worker as worker
from .mysql_transport import VerifiedTLSConnection, mysql_tls_options

SOCKET = "/run/rakurs-import-dispatch/dispatch.sock"
LOCK = "/run/rakurs-import-worker/executor.lock"
TIMEOUT = 300
RESPONSE_LIMIT = 512*1024


class Backend:
    def request(self, request):
        data = json.dumps(request, separators=(",", ":"), allow_nan=False).encode() + b"\n"
        if len(data) > 4096:
            raise ValueError("REQUEST_LIMIT")
        with closing(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) as conn:
            conn.settimeout(TIMEOUT)
            conn.connect(SOCKET)
            _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != 0:
                raise PermissionError("UNTRUSTED_DISPATCH_PEER")
            conn.sendall(data)
            with conn.makefile("rb") as stream:
                raw = stream.readline(RESPONSE_LIMIT+1)
        if not raw.endswith(b"\n") or len(raw) > RESPONSE_LIMIT:
            raise ValueError("INVALID_RESPONSE_LENGTH")
        response = json.loads(raw)
        if (not isinstance(response, dict) or set(response) != {"ok", "output"} or
                response["ok"] is not True or not isinstance(response["output"], str) or
                len(response["output"].encode()) > worker.MAX_RESULT):
            raise ValueError("DISPATCH_FAILED")
        return response["output"]

    def ready(self):
        if self.request({"operation": "ready"}) != "RAKURS_IMPORT_DISPATCH_V1_IDLE":
            raise RuntimeError("DISPATCH_NOT_READY")

    def archive(self, mode, batch, plan=None, *, token):
        queue.digest(batch)
        if mode not in ("audit", "verify", "apply") or (mode == "apply") != (plan is not None):
            raise ValueError("INVALID_OPERATION")
        request = {"operation": mode, "batch": batch, "token": queue.digest(token)}
        if plan is not None:
            request["plan"] = queue.digest(plan)
        return self.request(request)

    def derived(self, batch, day, subsystem, *, token):
        queue.digest(batch)
        queue.affected_days([day])
        if subsystem not in queue.SUBSYSTEMS:
            raise ValueError("INVALID_SUBSYSTEM")
        return self.request({"operation": "derived", "batch": batch,
                             "day": day.isoformat(), "subsystem": subsystem, "token": queue.digest(token)})


def connect():
    secret = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "queue-password"
    password = secret.read_text().rstrip("\r\n")
    if not password or len(password) > 1024:
        raise ValueError("INVALID_QUEUE_CREDENTIAL")
    return VerifiedTLSConnection(host="192.168.5.30", port=3306, database="rakurs",
                                 user="rakurs_import_worker", password=password,
                                 charset="utf8mb4", autocommit=False, connect_timeout=5,
                                 read_timeout=10, write_timeout=10,
                                 **mysql_tls_options(require_verified=True))


def main():
    with open(LOCK, "a", encoding="ascii") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        backend = Backend()
        # No job may be claimed unless the privileged executor confirms idle.
        backend.ready()
        with closing(connect()) as db:
            worked = worker.run_once(db, backend)
        print("IMPORT_WORKER_TICK=" + ("PROCESSED" if worked else "IDLE"), flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Do not emit credentials, raw backend output or uploaded measurements.
        print("IMPORT_WORKER_TICK=FAILED", flush=True)
        raise SystemExit(1)
