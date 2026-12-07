"""Durable one-in-flight archive journal; never authorizes network reads.

Write the original verified payload before its MySQL transaction. On SQL
transport failure, the worker closes the bus and reconnects normally.
Replay only the archived payload, never the physical request. One slot is
sufficient because every read is followed by synchronous archive admission.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import stat

import pymysql
from .modbus_archive import normalize
from .raw_register_events import persist_changes

LOG=logging.getLogger(__name__)
DIRECTORY=Path("/var/lib/rakurs-poller/outbox")
MAX_BYTES=16384
active=None


class OutboxBlocked(Exception):
    """Fatal admission/storage/integrity error, not a recoverable probe error."""


def identity(device):
    serial=device.get("serial_number")
    if not isinstance(serial,str) or not serial.strip():
        raise OutboxBlocked("Verified serial required for durable capture")
    return [int(device["id"]),device["device_key"],serial,device["gateway_ip"],
            int(device["gateway_port"]),device["transport"],int(device["slave_id"])]


def encode(payload,device,events):
    ident=identity(device)
    item=normalize(payload)
    if (item["device_key"]!=ident[1] or item["slave_id"]!=ident[6]
            or item["transport"]!=("gateway" if ident[5]=="rtu_tcp" else "modbus-tcp")
            or item["quality"] not in ("good","partial")
            or len(item["frames"])!=1 or item["fields"] or item["signals"]
            or item["source"] not in ("rakurs_poll_worker","rakurs_full_scan")
            or item["frames"][0]["function_code"] not in (3,4)
            or item["frames"][0]["requested_count"]>125
            or type(events) is not bool):
        raise OutboxBlocked("Unexpected durable capture identity or provenance")
    data=json.dumps({"version":1,"identity":ident,"events":events,"payload":payload},
                    sort_keys=True,separators=(",",":"),allow_nan=False).encode()
    if len(data)>MAX_BYTES:
        raise OutboxBlocked("Capture exceeds durable slot limit")
    return data


def secure_file(path):
    fd=os.open(path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode&0o077 or st.st_nlink!=1:
            raise OutboxBlocked("Insecure durable journal file")
        return fd
    except BaseException:
        os.close(fd)
        raise


class Journal:
    def __init__(self,directory):
        self.directory=Path(directory)
        self.lock=None
        self.db=None
        try:
            st=self.directory.lstat()
            if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode&0o077:
                raise OutboxBlocked("Private service-owned outbox directory required")
            self.lock=secure_file(self.directory/"collector.lock")
            fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            path=self.directory/"capture.sqlite3"
            os.close(secure_file(path))
            self.db=sqlite3.connect(path,timeout=2,isolation_level=None)
            if self.db.execute("PRAGMA journal_mode=DELETE").fetchone()[0]!="delete":
                raise OutboxBlocked("Durable rollback journal unavailable")
            self.db.execute("PRAGMA synchronous=EXTRA")
            if self.db.execute("PRAGMA synchronous").fetchone()[0]!=3:
                raise OutboxBlocked("Durable SQLite synchronization unavailable")
            self.db.execute("CREATE TABLE IF NOT EXISTS pending "
                            "(id INTEGER PRIMARY KEY CHECK(id=1), envelope BLOB NOT NULL, "
                            "sha256 TEXT NOT NULL)")
            fd=os.open(self.directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            self.pending()
        except Exception as exc:
            self.close()
            if isinstance(exc,OutboxBlocked):
                raise
            raise OutboxBlocked("Cannot open durable capture journal") from exc

    def close(self):
        try:
            if self.db is not None:
                self.db.close()
                self.db=None
        finally:
            if self.lock is not None:
                os.close(self.lock)
                self.lock=None

    def pending(self):
        try:
            row=self.db.execute("SELECT envelope,sha256 FROM pending WHERE id=1").fetchone()
            if row is None:
                return None
            data,digest=row
            if not isinstance(data,bytes) or len(data)>MAX_BYTES or hashlib.sha256(data).hexdigest()!=digest:
                raise OutboxBlocked("Durable capture checksum mismatch")
            entry=json.loads(data)
            if (entry["version"]!=1 or type(entry["events"]) is not bool
                    or not isinstance(entry["identity"],list) or len(entry["identity"])!=7):
                raise OutboxBlocked("Unknown durable capture format")
            return entry
        except OutboxBlocked:
            raise
        except Exception as exc:
            raise OutboxBlocked("Cannot validate durable capture") from exc

    def stage(self,payload,device,events=False):
        try:
            if self.pending() is not None:
                raise OutboxBlocked("Previous capture remains pending")
            data=encode(payload,device,events)
            self.db.execute("INSERT INTO pending VALUES (1,?,?)",
                            (data,hashlib.sha256(data).hexdigest()))
        except OutboxBlocked:
            raise
        except Exception as exc:
            raise OutboxBlocked("Cannot durably stage received capture") from exc

    def deliver(self,db,entry,persist):
        payload=entry["payload"]
        try:
            if entry["events"]:
                db.begin()
                try:
                    receipt=persist(db,payload,manage_transaction=False)
                    if receipt["status"]=="saved":
                        persist_changes(db,entry["identity"][0],normalize(payload),receipt["poll_id"])
                        db.commit()
                    elif receipt["status"]=="already_saved":
                        # Archive and raw events used the same original MySQL
                        # transaction. Fingerprint verification is in persist.
                        db.rollback()
                    else:
                        raise OutboxBlocked("Unrecognized MySQL receipt")
                except Exception:
                    db.rollback()
                    raise
            else:
                receipt=persist(db,payload)
            if receipt["status"] not in ("saved","already_saved"):
                raise OutboxBlocked("Unrecognized MySQL receipt")
            # Clear only after a committed or exact fingerprint-verified receipt.
            self.db.execute("DELETE FROM pending WHERE id=1")
            return receipt
        except (pymysql.MySQLError,OutboxBlocked):
            raise
        except Exception as exc:
            raise OutboxBlocked("Capture retained; archive admission failed") from exc

    def archive(self,db,payload,device,persist,*,events=False):
        self.stage(payload,device,events)
        return self.deliver(db,self.pending(),persist)

    def replay(self,db,ready_devices,persist):
        entry=self.pending()
        if entry is None:
            return None
        # Revalidate the registered device, including serial, gateway and slave.
        # A disabled or replaced device leaves the journal intact for review.
        device=next((d for d in ready_devices(db) if d["id"]==entry["identity"][0]),None)
        if device is None or identity(device)!=entry["identity"]:
            raise OutboxBlocked("Pending capture no longer matches commissioned device")
        try:
            encode(entry["payload"],device,entry["events"])
        except OutboxBlocked:
            raise
        except Exception as exc:
            raise OutboxBlocked("Pending capture validation failed") from exc
        receipt=self.deliver(db,entry,persist)
        LOG.warning("Durable capture recovered uid=%s receipt=%s",
                    entry["payload"]["poll_uid"],receipt["status"])
        return receipt


@contextmanager
def session():
    global active
    mode=os.getenv("RAKURS_CAPTURE_OUTBOX_APPROVED","NO")
    if mode not in ("YES","NO"):
        raise OutboxBlocked("Invalid durable capture approval")
    if mode=="NO":
        yield
        return
    if active is not None:
        raise OutboxBlocked("Durable collector already active")
    journal=Journal(DIRECTORY)
    active=journal
    try:
        yield
    finally:
        active=None
        journal.close()
