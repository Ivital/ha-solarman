#!/usr/bin/env python3
"""Prepare the dedicated append-only ingest SQL account. Default: offline plan.

Requires existing trusted MySQL CA with server IP SAN, dedicated Linux identity,
disabled service and an interactive DBA. Never starts polling or changes the
web account, commissioning flags, device configuration or historical data.
"""
import argparse
import getpass
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import subprocess
import sys

HOST="192.168.5.30"
CLIENT="192.168.5.31"
SCHEMA="rakurs"
SECRET=Path("/etc/rakurs-poller/mysql_password")
CA=Path("/etc/rakurs-poller/mysql-ca.pem")
READ_TABLES=("rakurs_poll_settings","rakurs_device_settings","rakurs_devices",
             "rakurs_parallel_members","rakurs_parallel_groups",
             "rakurs_modbus_poll_runs","rakurs_modbus_poll_fingerprints",
             "rakurs_poll_runtime")
APPEND_TABLES=("rakurs_modbus_poll_runs","rakurs_modbus_frames",
               "rakurs_modbus_register_samples","rakurs_device_events",
               "rakurs_modbus_poll_fingerprints")
RUNTIME_COLUMNS=("worker_heartbeat_utc","last_attempt_utc","last_success_utc",
                 "last_device_id","state","last_error")


def account(host=CLIENT):
    if host not in (CLIENT,"127.0.0.1"):
        raise ValueError("Fixed production or isolated CI account only")
    return f"'rakurs_ingest'@'{host}'"


def grants(host=CLIENT):
    target=account(host)
    return ([f"GRANT SELECT ON {SCHEMA}.{table} TO {target}" for table in READ_TABLES]
            +[f"GRANT INSERT ON {SCHEMA}.{table} TO {target}" for table in APPEND_TABLES]
            +[f"GRANT UPDATE ({','.join(RUNTIME_COLUMNS)}) ON "
              f"{SCHEMA}.rakurs_poll_runtime TO {target}"])


def check_version(version):
    m=re.match(r"^(8)\.(\d+)\.(\d+)(?:[-+].*)?$",version)
    if not m or tuple(map(int,m.groups()))<(8,0,22) or "MariaDB" in version:
        raise RuntimeError("MySQL 8.0.22+ required for SELECT-only FOR SHARE")


def connect(user,password):
    if __package__:
        from .mysql_transport import mysql_tls_options, VerifiedTLSConnection
    else:
        from mysql_transport import mysql_tls_options, VerifiedTLSConnection
    import pymysql
    return VerifiedTLSConnection(host=HOST,port=3306,database=SCHEMA,user=user,
        password=password,autocommit=True,connect_timeout=7,read_timeout=10,
        write_timeout=7,cursorclass=pymysql.cursors.DictCursor,
        **mysql_tls_options(require_verified=True))


def validate_connection(db):
    with db.cursor() as cur:
        cur.execute("SELECT VERSION() AS version,CURRENT_USER() AS account,CURRENT_ROLE() AS role")
        identity=cur.fetchone()
        check_version(identity["version"])
        if identity["account"]!="rakurs_ingest@"+CLIENT or identity["role"]!="NONE":
            raise RuntimeError("Unexpected authenticated account or active role")
        cur.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
        if not cur.fetchone()["Value"]:
            raise RuntimeError("TLS not established")
        cur.execute("SELECT enabled FROM rakurs_poll_settings WHERE id=1")
        setting=cur.fetchone()
        if not setting or setting["enabled"]:
            raise RuntimeError("Global polling must remain disabled")
    db.begin()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT id,kind FROM rakurs_devices ORDER BY id LIMIT 1 FOR SHARE")
            cur.fetchall()
            cur.execute("SELECT modbus_address FROM rakurs_parallel_members LIMIT 1 FOR SHARE")
            cur.fetchall()
            cur.execute("SELECT payload_sha256 FROM rakurs_modbus_poll_fingerprints LIMIT 1 FOR SHARE")
            cur.fetchall()
    finally:
        db.rollback()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--admin-user",default="Ivital")
    args=parser.parse_args()
    if not args.apply:
        print("TARGET="+account())
        print("REQUIRE_SSL=YES")
        for stmt in grants():print(stmt+";")
        print("MYSQL_WRITES=0 MODBUS_COMMANDS=0")
        return 0
    if os.geteuid()!=0 or not sys.stdin.isatty():
        raise RuntimeError("Interactive sudo session required")
    if os.environ.get("RAKURS_ISOLATED_RESTORE_VERIFIED")!="YES":
        raise RuntimeError("Verified isolated database restore required")
    service=pwd.getpwnam("rakurs-poller")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,32}",args.admin_user):
        raise ValueError("Invalid DBA account name")
    for path in (SECRET,Path("/etc/rakurs-poller/commissioned"),
                 Path("/etc/rakurs/poller-commissioned"),Path("/etc/rakurs/poller_mysql_password")):
        if path.exists() or path.is_symlink():
            raise RuntimeError("Existing credential or commissioning marker; stop")
    parent=SECRET.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid!=0 or parent.st_mode&0o022:
        raise RuntimeError("Unsafe credential directory")
    for prop,expected in (("LoadState","loaded"),("ActiveState","inactive"),("UnitFileState","disabled")):
        if subprocess.check_output(["systemctl","show","rakurs-poller.service",
                "-p",prop,"--value"],text=True).strip()!=expected:
            raise RuntimeError("Prepared poller must remain loaded, inactive and disabled")
    ca=CA.lstat()
    if not stat.S_ISREG(ca.st_mode) or ca.st_uid!=0 or ca.st_mode&0o022:
        raise RuntimeError("Trusted CA must be root-owned and not writable by others")
    subprocess.run(["runuser","-u","rakurs-poller","--","test","-r",str(CA)],check=True)
    os.environ["RAKURS_MYSQL_CA_FILE"]=str(CA)
    os.environ["RAKURS_MYSQL_REQUIRE_TLS"]="1"
    if input("Type PROVISION-RAKURS-INGEST: ").strip()!="PROVISION-RAKURS-INGEST":
        return 2
    admin=connect(args.admin_user,getpass.getpass("MySQL DBA password (hidden): "))
    password=secrets.token_urlsafe(48)
    created=False
    file_created=False
    try:
        with admin.cursor() as cur:
            cur.execute("SELECT VERSION() AS version,@@mandatory_roles AS mandatory_roles")
            metadata=cur.fetchone()
            check_version(metadata["version"])
            if metadata["mandatory_roles"]:
                raise RuntimeError("Mandatory roles require manual privilege audit")
            cur.execute("SELECT enabled FROM rakurs_poll_settings WHERE id=1")
            setting=cur.fetchone()
            if not setting or setting["enabled"]:
                raise RuntimeError("Global polling must remain disabled")
            # Deliberately no IF NOT EXISTS: never change an existing account.
            cur.execute("CREATE USER "+account()+" IDENTIFIED BY %s REQUIRE SSL",(password,))
            created=True
            for stmt in grants():cur.execute(stmt)
        test=connect("rakurs_ingest",password)
        try:validate_connection(test)
        finally:test.close()
        fd=os.open(SECRET,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        file_created=True
        with os.fdopen(fd,"wb") as out:
            os.fchown(out.fileno(),service.pw_uid,service.pw_gid)
            out.write((password+"\n").encode())
            out.flush()
            os.fsync(out.fileno())
        subprocess.run(["runuser","-u","rakurs-poller","--","test","-r",str(SECRET)],check=True)
        print("RAKURS_INGEST_ACCOUNT=PASS VERIFIED_TLS=PASS")
        print("RAW_ARCHIVE_APPEND_ONLY=YES SERVICE_STARTED=NO MODBUS_COMMANDS=0")
        return 0
    except BaseException:
        if file_created:SECRET.unlink(missing_ok=True)
        if created:
            try:
                with admin.cursor() as cur:cur.execute("DROP USER "+account())
            except Exception:
                print("ROLLBACK_ACCOUNT_FAILED=MANUAL_DBA_REVIEW_REQUIRED",file=sys.stderr)
        # Do not propagate SQL error text or potentially sensitive arguments.
        print("PROVISION_FAILED=YES",file=sys.stderr)
        return 2
    finally:
        admin.close()


if __name__=="__main__":
    raise SystemExit(main())
