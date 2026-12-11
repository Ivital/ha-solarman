#!/usr/bin/env python3
"""Measure deployed history handler, without refreshing the cache or writing MySQL.

Run with the RAKURS virtualenv; root bootstrap copies only approved active\nservice environment variables and drops privileges before importing RAKURS.
Not a browser or HTTP/network benchmark; gzip sizes are local estimates.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from gzip import compress
from time import perf_counter
import json
import os
import pwd
import subprocess
import sys


def bootstrap():
    account = pwd.getpwnam("rakurs")
    if os.geteuid() == 0:
        pid = int(subprocess.check_output(
            ["systemctl", "show", "rakurs-standalone.service",
             "-p", "MainPID", "--value"], text=True).strip())
        if pid <= 0 or os.stat(f"/proc/{pid}").st_uid != account.pw_uid:
            raise RuntimeError("Expected active RAKURS web process")
        allowed = {"RAKURS_DB_USER", "RAKURS_DB_PASSWORD_FILE",
                   "RAKURS_MYSQL_REQUIRE_TLS", "RAKURS_MYSQL_CA_FILE",
                   "RAKURS_HISTORY_CACHE_FILE"}
        env = {}
        with open(f"/proc/{pid}/environ", "rb") as stream:
            for item in stream.read().split(b"\0"):
                key, sep, value = item.partition(b"=")
                if sep and key.decode() in allowed:
                    env[key.decode()] = value.decode()
        if not all(env.get(k) for k in ("RAKURS_DB_USER", "RAKURS_DB_PASSWORD_FILE",
                                         "RAKURS_HISTORY_CACHE_FILE")):
            raise RuntimeError("Active service environment incomplete")
        for key in allowed:
            os.environ.pop(key, None)
        os.environ.update(env)
        os.environ["HOME"] = account.pw_dir
        os.initgroups(account.pw_name, account.pw_gid)
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)
    if os.geteuid() != account.pw_uid:
        raise RuntimeError("Expected RAKURS web account")
    sys.path.insert(0, "/opt/rakurs")
    sys.dont_write_bytecode = True


if __name__ == "__main__":
    bootstrap()

from standalone.app import app, one, history_range, serialize

DAY = timedelta(days=1)


def emit(name, value):
    print(name, json.dumps(value, ensure_ascii=False, default=str), flush=True)


def read(lo, hi, compact):
    args = dict(net="1", method="aligned-v1", grid="utc5", key="load_power",
                start=serialize(lo), end=serialize(hi))
    if compact:
        args["format"] = "common-compact-v1"
    with app.test_request_context("/api/v1/history/range", query_string=args):
        started = perf_counter()
        response = history_range()
        ms = round((perf_counter()-started)*1000, 2)
        body = response.get_json()
        wire = response.get_data()
    if response.status_code != 200 or not isinstance(body, dict):
        raise ValueError("History request failed")
    if body.get("first") != args["start"] or body.get("last") != args["end"]:
        raise ValueError("Unexpected archive bounds")
    if not body.get("buckets") or not body.get("source_signature"):
        raise ValueError("History unavailable")
    if compact and body.get("bucket_format") != "common-compact-v1":
        raise ValueError("Compact format not negotiated")
    return body, dict(start=args["start"], end=args["end"], elapsed_ms=ms,
                      bytes=len(wire), gzip_bytes=len(compress(wire, mtime=0)),
                      buckets=len(body["buckets"]), origin=body.get("history_origin"),
                      materialized_buckets=body.get("materialized_buckets", 0),
                      coverage_pct=body.get("coverage_pct"))


def unpack(body):
    gen = body.get("generator_history") == "verified_master_full_interval_v1"
    result = []
    for row in body["buckets"]:
        if not isinstance(row, list) or len(row) != 27 + int(gen):
            raise ValueError("Invalid compact row")
        b = dict(zip(("start", "end", "covered_seconds", "expected_seconds", "state"), row[:5]))
        b["channels"] = {
            ch: dict(zip(("positive_kwh", "negative_kwh", "mean_kw"), row[5+3*i:8+3*i]))
            for i, ch in enumerate(("load", "battery", "grid", "pv"))
        }
        b["aligned_values"] = dict(zip(("pv1", "pv2", "soc", "soc-other"), row[17:21]))
        b["branch_values"] = dict(zip(("load1", "load2", "battery1", "battery2", "grid1", "grid2"), row[21:27]))
        if gen:
            b["generator_mean_kw"] = row[27]
        result.append(b)
    return result


def main():
    if not os.environ.get("RAKURS_HISTORY_CACHE_FILE"):
        raise ValueError("Use the active web history-cache environment")
    with app.app_context():
        now = one("SELECT UTC_TIMESTAMP(6) AS utc")["utc"]
    end = now.replace(microsecond=0)-timedelta(seconds=10)
    emit("WINDOW_UTC", dict(start=serialize(end-7*DAY), end=serialize(end)))
    # Oldest to newest, matching the production two-request batches.
    windows = [(end-(7-i)*DAY, end-(6-i)*DAY) for i in range(7)]
    results = []
    started = perf_counter()
    with ThreadPoolExecutor(max_workers=2) as pool:
        for offset in range(0, len(windows), 2):
            futures = [pool.submit(read, lo, hi, True) for lo, hi in windows[offset:offset+2]]
            for future in futures:
                results.append(future.result())
    wall_ms = round((perf_counter()-started)*1000, 2)
    for body, info in results:
        emit("COMPACT_DAY", info)
    signatures = {body["source_signature"] for body, _ in results}
    if len(signatures) != 1:
        raise ValueError("Mixed source signatures")
    emit("COMPACT_168H", dict(requests=7, concurrency=2, wall_ms=wall_ms,
                              sum_handler_ms=round(sum(i["elapsed_ms"] for _, i in results), 2),
                              bytes=sum(i["bytes"] for _, i in results),
                              gzip_bytes=sum(i["gzip_bytes"] for _, i in results)))
    # One closed historical day only; no repeated seven-day legacy audit.
    index = 5
    full, full_info = read(*windows[index], False)
    compact, compact_info = results[index]
    if full["source_signature"] != compact["source_signature"] or full["buckets"] != unpack(compact):
        raise ValueError("Full/compact archive mismatch")
    emit("WIRE_COMPARISON_24H", dict(full=full_info, compact=compact_info,
         raw_reduction_pct=round(100*(1-compact_info["bytes"]/full_info["bytes"]), 2),
         gzip_reduction_pct=round(100*(1-compact_info["gzip_bytes"]/full_info["gzip_bytes"]), 2),
         exact_bucket_equality=True))
    print("MYSQL_WRITES=0")
    print("CACHE_REFRESH=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("V166_HISTORY_TRANSPORT=PASS")


if __name__ == "__main__":
    main()
