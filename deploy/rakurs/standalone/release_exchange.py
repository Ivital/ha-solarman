#!/usr/bin/env python3
"""Linux atomic directory exchange, with inode checks for interrupted deploys.

No fallback to two renames: unsupported filesystems fail closed.
"""
import argparse
import ctypes
import os
import stat
from pathlib import Path

AT_FDCWD = -100
RENAME_EXCHANGE = 2


def identity(path):
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("Release path must be a real directory, not a symlink")
    return f"{info.st_dev}:{info.st_ino}"


def exchange(left, right, expected_left, expected_right):
    left, right = Path(left), Path(right)
    if left.parent.resolve() != right.parent.resolve() or left == right:
        raise ValueError("Release directories must be distinct siblings")
    if identity(left) != expected_left or identity(right) != expected_right:
        raise ValueError("Release identity changed; refusing exchange")
    if expected_left.split(":")[0] != expected_right.split(":")[0]:
        raise ValueError("Cross-filesystem exchange refused")
    libc = ctypes.CDLL(None, use_errno=True)
    rename = libc.renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                       ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(AT_FDCWD, os.fsencode(left), AT_FDCWD, os.fsencode(right), RENAME_EXCHANGE):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    if identity(left) != expected_right or identity(right) != expected_left:
        raise RuntimeError("Post-exchange identity mismatch")
    # Persist directory metadata; callers must still handle abrupt power loss.
    fd = os.open(left.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    probe = sub.add_parser("identity")
    probe.add_argument("path")
    swap = sub.add_parser("exchange")
    for name in ("left", "right", "expected_left", "expected_right"):
        swap.add_argument(name)
    args = parser.parse_args()
    if args.action == "identity":
        print(identity(args.path))
    else:
        exchange(args.left, args.right, args.expected_left, args.expected_right)


if __name__ == "__main__":
    main()
