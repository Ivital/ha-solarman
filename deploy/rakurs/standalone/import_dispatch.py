"""Fixed-operation privileged dispatcher for the isolated import worker.

No shell, arbitrary paths, request credentials or root SQL writes.
Only a root-installed code tree may be used. Deployment is separate.
"""
from contextlib import closing
from datetime import date
import json
import os
from pathlib import Path
import pwd
import re
import signal
import socket
import stat
import struct
import subprocess
import tempfile
import sys

from . import import_jobs as queue
from .mysql_transport import VerifiedTLSConnection, mysql_tls_options

ROOT = Path("/opt/rakurs-import-dispatch")
UNIT = "rakurs-import-derived.service"
LIMIT = 4096
MAX_OUTPUT = 65536
ENTRY = ('import runpy,sys; root=sys.argv.pop(1); '
         'sys.path.insert(0,root+"/deploy/rakurs"); '
         'runpy.run_path(root+"/tests/rakurs_import_replay.py",run_name="__main__")')
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}


def diagnostic(stage, exc=None, **fields):
    """Only fixed stage names, exception classes and numeric status; no payloads."""
    row = {"stage": stage, **fields}
    if exc is not None:
        row["exception"] = type(exc).__name__
        if isinstance(exc, OSError) and type(exc.errno) is int:
            row["errno"] = exc.errno
        elif type(exc).__module__.startswith("pymysql.") and exc.args and type(exc.args[0]) is int:
            row["mysql_code"] = exc.args[0]
    print("IMPORT_DISPATCH_DIAGNOSTIC=" + json.dumps(row, sort_keys=True),
          file=sys.stderr, flush=True)


def child_error(stream):
    # Never include child stderr itself. Extract only bounded known categories.
    stream.seek(0, os.SEEK_END)
    stream.seek(max(0, stream.tell() - 8192))
    data = stream.read(8192)
    match = re.search(rb"(?m)^MYSQL_ERROR=([0-9]{1,5})\s*$", data)
    if match:
        return "MYSQL_" + match.group(1).decode("ascii")
    for label in (b"PermissionError", b"FileNotFoundError", b"ModuleNotFoundError",
                  b"TimeoutError", b"RuntimeError", b"ValueError", b"AssertionError",
                  b"OperationalError", b"setpriv:", b"Traceback"):
        if label in data:
            return label.decode("ascii").rstrip(":")
    return "UNCLASSIFIED" if data else "EMPTY"


def checked(stage, fn, *args):
    try:
        return fn(*args)
    except Exception as exc:
        diagnostic(stage, exc)
        raise


def unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("DUPLICATE_KEY")
        result[key] = value
    return result


def request(raw):
    if not raw.endswith(b"\n") or len(raw) > LIMIT:
        raise ValueError("REQUEST_LIMIT")
    item = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(item, dict):
        raise ValueError("INVALID_REQUEST")
    op = item.get("operation")
    if op == "ready" and set(item) == {"operation"}:
        return item
    keys = {"operation", "batch", "token"}
    if op == "apply":
        keys.add("plan")
    elif op == "derived":
        keys.update(("day", "subsystem"))
    elif op not in ("audit", "verify"):
        raise ValueError("INVALID_OPERATION")
    if set(item) != keys:
        raise ValueError("INVALID_KEYS")
    queue.digest(item["batch"])
    queue.digest(item["token"])
    if op == "apply":
        queue.digest(item["plan"])
    if op == "derived":
        day = date.fromisoformat(item["day"])
        if day.isoformat() != item["day"] or item["subsystem"] not in queue.SUBSYSTEMS:
            raise ValueError("INVALID_STAGE")
        queue.affected_days([day])
    return item


def authorize(db, item):
    """Read-only lease check, performed immediately before dispatch."""
    op, batch, token = item["operation"], item["batch"], item["token"]
    with db.cursor() as cur:
        if op == "derived":
            cur.execute("SELECT 1 FROM rakurs_import_job_steps s JOIN rakurs_import_jobs j "
                        "ON j.batch_sha256=s.batch_sha256 WHERE s.batch_sha256=%s "
                        "AND s.local_day=%s AND s.subsystem=%s AND s.state='running' "
                        "AND s.lease_token=%s AND s.lease_until_utc>UTC_TIMESTAMP(6)+INTERVAL 300 SECOND "
                        "AND j.phase='refresh' AND j.state='queued'",
                        (batch, item["day"], item["subsystem"], token))
            if cur.fetchone() != (1,):
                raise PermissionError("STALE_STEP")
            return
        cur.execute("SELECT phase,plan_sha256 FROM rakurs_import_jobs WHERE batch_sha256=%s "
                    "AND state='running' AND lease_token=%s "
                    "AND lease_until_utc>UTC_TIMESTAMP(6)+INTERVAL 300 SECOND", (batch, token))
        row = cur.fetchone()
        if row is None:
            raise PermissionError("STALE_JOB")
        phase, plan = row
        if (op == "verify" and phase in ("verify", "plan_refresh")) or (op == "audit" and phase == "audit"):
            return
        if op == "apply" and phase == "apply" and plan == item["plan"]:
            return
        raise PermissionError("UNAPPROVED_OPERATION")


def connect():
    password = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "dispatch-password").read_text().rstrip("\r\n")
    if not password or len(password) > 1024:
        raise ValueError("INVALID_CREDENTIAL")
    return VerifiedTLSConnection(host="192.168.5.30", database="rakurs",
        user="rakurs_import_dispatch", password=password, autocommit=True,
        connect_timeout=5, read_timeout=10, write_timeout=10,
        **mysql_tls_options(require_verified=True))


def trusted_tree():
    # Reject links or writable source trees before using code as another UID.
    for path in [ROOT, *ROOT.parents]:
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("UNTRUSTED_ROOT")
    for path in ROOT.rglob("*"):
        info = path.lstat()
        if (not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))
                or info.st_uid != 0 or info.st_mode & 0o022):
            raise PermissionError("UNTRUSTED_SOURCE")


def as_user(user, env, python, args):
    account = pwd.getpwnam(user)
    if account.pw_uid == 0:
        raise PermissionError("ROOT_CHILD_FORBIDDEN")
    return ["/usr/bin/setpriv", "--reuid", str(account.pw_uid),
            "--regid", str(account.pw_gid), "--init-groups", "--no-new-privs",
            "/usr/bin/env", "-i", *[f"{k}={v}" for k,v in (ENV | env).items()],
            python, *args]


def privilege_ready():
    """Prove the same fixed UID transitions as archive(), before claiming a lease."""
    for user in ("rakurs", "rakurs-decoder"):
        account = pwd.getpwnam(user)
        command = as_user(user, {}, "/usr/bin/id", ["-u"])
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=5, check=True, cwd="/", env=ENV)
        if account.pw_uid == 0 or result.stdout.strip() != str(account.pw_uid).encode("ascii"):
            raise PermissionError("CHILD_UID_MISMATCH")


def stop_process(proc):
    if proc is None:
        return
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.wait(timeout=10)


def archive(item):
    trusted_tree()
    batch, op = item["batch"], item["operation"]
    export = as_user("rakurs", {
        "RAKURS_JSONL_INBOX": "/var/lib/rakurs-jsonl-inbox",
        "RAKURS_MYSQL_REQUIRE_TLS": "1",
        "RAKURS_MYSQL_CA_FILE": "/etc/rakurs/mysql-ca.pem"},
        "/var/lib/rakurs/.venv/bin/python",
        ["-I","-B","-u","-c",ENTRY,str(ROOT),"export",batch])
    args = ["-I","-B","-u","-c",ENTRY,str(ROOT),op,batch]
    if op == "apply":
        args.append(item["plan"])
    decode = as_user("rakurs-decoder", {
        "RAKURS_MYSQL_REQUIRE_TLS": "1",
        "RAKURS_DECODER_PASSWORD_FILE": "/etc/rakurs-decoder/mysql_password",
        "RAKURS_MYSQL_CA_FILE": "/etc/rakurs-decoder/mysql-ca.pem"},
        "/opt/rakurs-decoder/.venv/bin/python", args)
    reader = decoder = None
    with tempfile.TemporaryFile() as export_err, tempfile.TemporaryFile() as decode_err:
        try:
            reader = subprocess.Popen(export, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=export_err, start_new_session=True, cwd="/", env=ENV)
            decoder = subprocess.Popen(decode, stdin=reader.stdout, stdout=subprocess.PIPE,
                                       stderr=decode_err, start_new_session=True, cwd="/", env=ENV)
            reader.stdout.close()
            raw, _ = decoder.communicate(timeout=240)
            export_rc = reader.wait(timeout=10)
            if decoder.returncode != 0 or export_rc != 0 or len(raw)>MAX_OUTPUT:
                diagnostic("archive_children", export_rc=export_rc, decoder_rc=decoder.returncode,
                           export_error=child_error(export_err), decoder_error=child_error(decode_err),
                           output_limit=len(raw)>MAX_OUTPUT)
                raise RuntimeError("ARCHIVE_BACKEND_FAILED")
            return raw.decode("utf-8", errors="strict")
        finally:
            if reader is not None and reader.stdout is not None:
                reader.stdout.close()
            try:
                stop_process(decoder)
            finally:
                stop_process(reader)


def idle():
    # A transient unit may outlive its client. Never admit another operation
    # while it is still active or its state cannot be established.
    out = subprocess.run(["/usr/bin/systemctl","show",UNIT,"-p","ActiveState","--value"],
                         env=ENV, capture_output=True, timeout=5, check=False)
    if out.stdout.strip() not in (b"inactive", b"failed"):
        raise RuntimeError("DISPATCH_NOT_IDLE")
    return "RAKURS_IMPORT_DISPATCH_V1_IDLE"


def derived(item):
    day, subsystem = item["day"], item["subsystem"]
    roots = {"site": ("/opt/rakurs-site-rollup","site_rollup_refresh"),
             "energy": ("/opt/rakurs-rollup","energy_rollup_refresh"),
             "mppt": ("/opt/rakurs-mppt-rollup","mppt_rollup")}
    command = ["/usr/bin/systemd-run","--quiet","--wait","--pipe","--collect",
               "--unit="+UNIT, "-p","UMask=0077","-p","NoNewPrivileges=yes",
               "-p","ProtectSystem=strict","-p","PrivateTmp=yes","-p","RuntimeMaxSec=240"]
    if subsystem in roots:
        root, module = roots[subsystem]
        args = ["--from",day,"--through",day]
        if subsystem == "site":
            args += ["--apply"]
        if subsystem == "mppt":
            args = ["refresh","--date",day]
            command += ["-p","LoadCredential=pv-topology.json:/etc/rakurs/pv-topology.json"]
        command += ["--uid=rakurs-rollup","--working-directory="+root,
                    "--setenv=PYTHONPATH="+root+"/deploy/rakurs:/opt/rakurs-rollup/packages",
                    "/usr/bin/python3","-B","-S","-m","standalone."+module,*args]
    else:
        prefix = "--site-calendar-" if subsystem == "site_calendar" else "--calendar-"
        settings = {"PYTHONPATH":"/opt/rakurs","PYTHONNOUSERSITE":"1",
                    "RAKURS_DB_USER":"rakurs_web",
                    "RAKURS_DB_PASSWORD_FILE":"/etc/rakurs/mysql_password",
                    "RAKURS_SESSION_SECRET_FILE":"/etc/rakurs/session_secret",
                    "RAKURS_MYSQL_REQUIRE_TLS":"1","RAKURS_MYSQL_CA_FILE":"/etc/rakurs/mysql-ca.pem"}
        command += ["--uid=rakurs","--working-directory=/opt/rakurs",
                    "-p","ReadWritePaths=/var/cache/rakurs-history",
                    *["--setenv="+k+"="+v for k,v in settings.items()],
                    "/var/lib/rakurs/.venv/bin/python","-B","-P","-m","standalone.daily_report_cache",
                    prefix+"from",day,prefix+"through",day]
    try:
        out = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=270, check=True, env=ENV)
        if len(out.stdout)>MAX_OUTPUT:
            raise ValueError("OUTPUT_LIMIT")
        return out.stdout.decode("utf-8",errors="strict")
    finally:
        # If the transient child is still alive, stop it before another lease.
        try:
            idle()
        except RuntimeError:
            subprocess.run(["/usr/bin/systemctl","stop",UNIT],env=ENV,
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15,check=True)
            idle()


def dispatch(item):
    checked("idle", idle)
    if item["operation"] == "ready":
        checked("privilege_ready", privilege_ready)
        return "RAKURS_IMPORT_DISPATCH_V1_IDLE"
    with closing(checked("connect", connect)) as db:
        checked("authorize", authorize, db, item)
    return (checked("derived", derived, item) if item["operation"] == "derived"
            else checked("archive", archive, item))


def handle(conn, uid):
    _, peer_uid, _ = struct.unpack("3i",conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
    if peer_uid != uid:
        return
    conn.settimeout(5)
    try:
        with conn.makefile("rb") as stream:
            item = request(stream.readline(LIMIT+1))
        result = dispatch(item)
        response = {"ok":True,"output":result}
    except Exception as exc:
        diagnostic("handle", exc)
        response = {"ok":False,"output":"DISPATCH_FAILED"}
    try:
        conn.sendall(json.dumps(response,separators=(",",":")).encode()+b"\n")
    except OSError:
        pass


def main():
    if os.geteuid()!=0 or int(os.environ.get("LISTEN_PID","0"))!=os.getpid() or os.environ.get("LISTEN_FDS")!="1":
        raise RuntimeError("SOCKET_ACTIVATION_REQUIRED")
    uid = pwd.getpwnam("rakurs-import-worker").pw_uid
    if uid==0:
        raise PermissionError("INVALID_WORKER_UID")
    trusted_tree()
    with socket.socket(fileno=3) as listener:
        if listener.family!=socket.AF_UNIX or not listener.getsockopt(socket.SOL_SOCKET,socket.SO_ACCEPTCONN):
            raise RuntimeError("INVALID_LISTENER")
        while True:
            conn,_ = listener.accept()
            with conn:
                handle(conn,uid)


if __name__=="__main__":
    main()
