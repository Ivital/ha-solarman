"""Online SQLite backup of operational incident metadata, never telemetry.

No restore into the active store, no network, no automatic deletion.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
from time import monotonic

SOURCE=Path("/var/lib/rakurs-alerts/incidents.sqlite3")
DEST=Path("/var/backups/rakurs-incidents")
MAX_SECONDS=30


def connect_read(path):
    return sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)


def inspect(db):
    if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
        raise ValueError("Incident store integrity check failed")
    count,high=db.execute("SELECT COUNT(*),COALESCE(MAX(id),0) FROM incidents").fetchone()
    state=json.loads(db.execute("SELECT payload FROM monitor_state WHERE id=1").fetchone()[0])
    if state.get("version")!=1 or not isinstance(state.get("rules"),dict) or not isinstance(state.get("events"),list):
        raise ValueError("Invalid monitor checkpoint")
    # Prove checkpoint transitions are present in the same database snapshot.
    def fingerprint(item):
        record={k:item.get(k) for k in ("key","label","kind","at","start","reason")}
        for key in ("at","start"):
            if record[key] is not None:
                t=datetime.fromisoformat(record[key])
                if t.tzinfo is None:
                    t=t.replace(tzinfo=timezone.utc)
                record[key]=t.astimezone(timezone.utc).isoformat().replace("+00:00","Z")
        payload=json.dumps(record,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        return hashlib.sha256(payload.encode()).hexdigest()
    for item in state["events"]:
        if db.execute("SELECT 1 FROM incidents WHERE fingerprint=?",(fingerprint(item),)).fetchone() is None:
            raise ValueError("Checkpoint transition missing from journal")
    return {"events":count,"max_id":high,"checkpoint_utc":state.get("checked_at_utc"),
            "checkpoint_events":len(state["events"])}


def backup(source=SOURCE,dest=DEST):
    source,dest=Path(source),Path(dest)
    if source.is_symlink() or not source.is_file():
        raise ValueError("Incident source missing or unsafe")
    meta=dest.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid!=os.geteuid() or meta.st_mode&0o077:
        raise ValueError("Backup directory must be private and owned by service UID")
    if source.resolve().parent==dest.resolve():
        raise ValueError("Backup must be outside active store directory")
    deadline=monotonic()+MAX_SECONDS
    def progress(status,remaining,total):
        if monotonic()>deadline:
            raise TimeoutError("SQLite backup exceeded budget")
    fd,name=tempfile.mkstemp(prefix=".incident-",suffix=".tmp",dir=dest)
    os.close(fd)
    tmp=Path(name)
    try:
        with closing(connect_read(source)) as src, closing(sqlite3.connect(tmp,timeout=2)) as dst:
            src.backup(dst,pages=128,progress=progress,sleep=.05)
            dst.commit()
        with closing(connect_read(tmp)) as db:
            info=inspect(db)
        # Restore to a separate temporary database and verify logical parity.
        with tempfile.TemporaryDirectory(prefix="restore-",dir=dest) as folder:
            restored=Path(folder)/"restored.sqlite3"
            with closing(connect_read(tmp)) as src, closing(sqlite3.connect(restored,timeout=2)) as dst:
                src.backup(dst,pages=128,progress=progress,sleep=.05)
                dst.commit()
            with closing(connect_read(restored)) as db:
                if inspect(db)!=info:
                    raise ValueError("Isolated restore differs")
        os.chmod(tmp,0o600)
        with tmp.open("rb") as stream:
            digest=hashlib.file_digest(stream,"sha256").hexdigest()
            os.fsync(stream.fileno())
        stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        target=dest/("incidents-"+stamp+"-"+digest[:12]+".sqlite3")
        # Hardlink publication is atomic and never overwrites an existing copy.
        os.link(tmp,target)
        fd=os.open(dest,os.O_DIRECTORY|os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return dict(info,backup=str(target),sha256=digest,bytes=target.stat().st_size,
                    integrity="PASS",isolated_restore="PASS",active_restore=False,
                    mysql_writes=0,modbus_commands=0)
    finally:
        tmp.unlink(missing_ok=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    print("INCIDENT_BACKUP_PASS",json.dumps(backup(),ensure_ascii=False,sort_keys=True))
