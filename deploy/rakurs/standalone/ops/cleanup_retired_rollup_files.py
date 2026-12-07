#!/usr/bin/env python3
"""Reconcile only retired files in the isolated rollup mirror; no service/DB operations."""
import argparse
import os
from pathlib import Path
import shutil
import stat
import tempfile

LIVE = Path("/opt/rakurs-rollup/deploy/rakurs/standalone")
REMOVED = {"migrate_rakurs.sh", "remove_legacy_ha_now.sh",
           "retire_homeassistant.sh", "switch_rakurs_nginx.sh"}
UPDATED = {"README_UA.md", "DEYE_V1053_REGISTER_AUDIT_UA.md"}


def inventory(root):
    result = {}
    if not root.is_dir() or root.is_symlink():
        raise ValueError(f"Invalid source root: {root}")
    for current, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in {"ops", "__pycache__"}]
        for d in dirs:
            if (Path(current) / d).is_symlink():
                raise ValueError(f"Directory symlink: {d}")
        for n in names:
            if n.endswith((".pyc", ".pyo")):
                continue
            p = Path(current) / n
            if not p.is_file() or not p.resolve().is_relative_to(root.resolve()):
                raise ValueError(f"Invalid source file: {p}")
            result[str(p.relative_to(root))] = p
    return result


def atomic_restore(src, dest, st):
    fd, name = tempfile.mkstemp(prefix=".rakurs-cleanup-", dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(src.read_bytes())
            os.fchown(out.fileno(), st.st_uid, st.st_gid)
            os.fchmod(out.fileno(), stat.S_IMODE(st.st_mode))
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, dest)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("old", type=Path)
    p.add_argument("new", type=Path)
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()
    old, new, live = map(inventory, (args.old, args.new, LIVE))
    removed = set(old) - set(new)
    changed = {k for k in set(old) & set(new)
               if old[k].read_bytes() != new[k].read_bytes()}
    if removed != REMOVED or changed != UPDATED or set(new) - set(old):
        raise ValueError(f"Unexpected source delta: removed={removed}, changed={changed}")
    if set(live) == set(new) and all(live[k].read_bytes() == v.read_bytes() for k, v in new.items()):
        print("ROLLUP_CLEANUP_ALREADY_MATCHES=YES")
        return
    if set(live) != set(old):
        raise ValueError("Live rollup inventory differs from accepted baseline")
    for k, v in old.items():
        if v.read_bytes() != live[k].read_bytes():
            raise ValueError(f"Unexpected live drift: {k}")
    for k in sorted(REMOVED | UPDATED):
        if live[k].is_symlink():
            raise ValueError(f"Refusing symlink: {k}")
    print("ROLLUP_CLEANUP_PREFLIGHT=PASS")
    print(f"ROLLUP_BEFORE={len(old)} ROLLUP_AFTER={len(new)}")
    if not args.apply:
        return
    backup = Path(tempfile.mkdtemp(prefix="rakurs-retired-rollup-", dir="/var/backups"))
    stats = {k: live[k].stat() for k in REMOVED | UPDATED}
    for k in sorted(stats):
        shutil.copy2(live[k], backup / k)
        if (backup / k).read_bytes() != old[k].read_bytes():
            raise ValueError(f"Backup mismatch: {k}")
    print(f"ROLLUP_CLEANUP_BACKUP={backup}", flush=True)
    try:
        for k in sorted(UPDATED):
            atomic_restore(new[k], LIVE / k, stats[k])
        for k in sorted(REMOVED):
            (LIVE / k).unlink()
        actual = inventory(LIVE)
        if set(actual) != set(new) or any(actual[k].read_bytes() != v.read_bytes() for k, v in new.items()):
            raise ValueError("Post-cleanup verification failed")
    except BaseException:
        for k in sorted(stats):
            atomic_restore(backup / k, LIVE / k, stats[k])
        print("ROLLUP_CLEANUP_ROLLBACK=PASS", flush=True)
        raise
    print(f"ROLLUP_TREE_EXACT=PASS FILES={len(new)}")
    print("ROLLUP_CLEANUP=PASS")
    print("SERVICES_RESTARTED=0 MYSQL_WRITES=0")


if __name__ == "__main__":
    main()
