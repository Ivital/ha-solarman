"""Manual server acceptance. Run under the existing read-only web account.

Arguments: active app.py, staged app.py. Do not run as a regular unit test.
Uses a consistent snapshot and bounded SELECTs, without writing or polling.
"""
import ast
import json
import sys
from collections import Counter
from datetime import timedelta
from pathlib import Path
from time import monotonic

from standalone import app as web


def emit(label, value):
    print(label, json.dumps(value, default=str, ensure_ascii=False), flush=True)


def main():
    started = monotonic()
    timings = []
    with web.app.app_context():
        devices = web.parallel_registered_devices()
    assert {d["id"] for d in devices} == {1, 2}
    by_key = {d["device_key"]: d["id"] for d in devices}
    db = web.open_db()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")

        def query(sql, args=()):
            assert sql.startswith("SELECT ")
            t = monotonic()
            try:
                with db.cursor() as cur:
                    cur.execute("SELECT /*+ MAX_EXECUTION_TIME(2500) */ " + sql[7:], args)
                    return list(cur.fetchall())
            finally:
                timings.append((monotonic() - t) * 1000)

        def one(sql, args=()):
            data = query(sql, args)
            return data[0] if data else None

        names = {"latest", "history_range", "parallel_archive_frame",
                 "physical_metadata_reports", "current_selected_signal_rows",
                 "archive_signal_evidence"}

        def namespace(filename):
            tree = ast.parse(Path(filename).read_text(encoding="utf-8"))
            nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
            for node in nodes:
                node.decorator_list = []
            ns = dict(vars(web))
            ns.update(rows=query, one=one, parallel_registered_devices=lambda: devices,
                      selected_overview_device_id=lambda: by_key.get(web.request.args.get("device"), 1))
            exec(compile(ast.Module(body=nodes, type_ignores=[]), filename, "exec"), ns)
            return ns

        old, new = map(namespace, sys.argv[1:])
        catalog = query("SELECT id,signal_key FROM rakurs_signals ORDER BY id")
        assert 0 < len(catalog) <= 500
        branch = ("(SELECT signal_id,device_id,value_decimal,raw_value,quality,"
                  "observed_at_utc,ingest_source FROM rakurs_samples FORCE INDEX (PRIMARY) "
                  "WHERE device_id=%s AND signal_id=%s ORDER BY observed_at_utc DESC LIMIT 1)")

        def reference(did):
            data = []
            for i in range(0, len(catalog), 48):
                chunk = catalog[i:i+48]
                data.extend(query(
                    "SELECT s.signal_key,s.label_uk,s.unit,m.value_decimal,m.raw_value,"
                    "m.quality,m.observed_at_utc,m.ingest_source FROM (" +
                    " UNION ALL ".join(branch for _ in chunk) +
                    ") AS m JOIN rakurs_signals s ON s.id=m.signal_id",
                    tuple(v for row in chunk for v in (did, row["id"]))))
            return data

        def indexed(records):
            result = {r["signal_key"]: r for r in records}
            assert len(result) == len(records)
            return result

        def endpoint(ns, name, path, args):
            with web.app.test_request_context(path, query_string=args):
                response = ns[name]()
                assert response.status_code == 200
                return response.get_json()

        def iso(dt):
            return dt.isoformat(timespec="microseconds") + "Z"

        now = one("SELECT UTC_TIMESTAMP(6) AS utc")["utc"]
        hi = now - timedelta(minutes=2)
        lo = hi - timedelta(minutes=30)
        emit("AUDIT_WINDOW", {"from": lo, "through": hi})
        states = Counter()
        frames = 0
        history_samples = 0
        for device in devices:
            did = device["id"]
            key = device["device_key"]
            print("=== DEVICE", did, "===", flush=True)
            new["rows"] = lambda sql, args: (sql, args)
            try:
                statement, params = new["current_selected_signal_rows"](did)
            finally:
                new["rows"] = query
            with db.cursor() as cur:
                cur.execute("EXPLAIN " + statement, params)
                plan = list(cur.fetchall())
            lookup = [r for r in plan if r["table"] == "mx"]
            emit("LATEST_LOOKUP_PLAN", {"device_id": did, "rows": lookup})
            assert lookup and all(r["key"] == "PRIMARY" and r["type"] in
                                  {"ref", "eq_ref", "range", "const"} for r in lookup), lookup

            t = monotonic()
            a = indexed(reference(did))
            ref_ms = (monotonic() - t) * 1000
            t = monotonic()
            b = indexed(new["current_selected_signal_rows"](did))
            new_ms = (monotonic() - t) * 1000
            removed = sorted(set(a) - set(b))
            added = sorted(set(b) - set(a))
            changed = sorted(k for k in set(a) & set(b) if a[k] != b[k])
            emit("SELECTED_COMPARISON", {"device_id": did, "reference": len(a),
                 "candidate": len(b), "removed": removed, "added": added,
                 "changed": changed, "reference_ms": round(ref_ms, 3),
                 "candidate_ms": round(new_ms, 3)})
            assert not (removed or added or changed)
            assert new_ms < 2500

            keys = ("pv_power", "load_power", "grid_power", "battery_power",
                    "battery_current", "battery_soc", "battery_voltage", "bms_current")
            for requested in (("battery_soc",), keys):
                args = {"device": key, "keys": ",".join(requested)}
                # Independent raw reference + existing metadata precedence.
                expected = {k: web.serialize(a[k]) for k in requested if k in a}
                expected.pop("bms_current", None)
                for k, item in old["physical_metadata_reports"](did, requested).items():
                    if k not in expected or expected[k].get("ingest_source") != "rakurs_verified_decoder":
                        expected[k] = web.serialize(item)
                for k, item in expected.items():
                    if k in ("grid_power", "load_power", "battery_power", "battery_current") and item.get("ingest_source") == "rakurs_verified_decoder":
                        item.update(report_only=True, sign_verified=False)
                report = endpoint(new, "latest", "/api/v1/latest", args)
                assert report == {"data_source": "mysql", "values": expected,
                                  "primary_device_id": did, "aggregate_verified": False}
                emit("LATEST_MATCH", {"device_id": did, "keys": len(requested), "values": len(expected)})

            for signal in ("pv_power", "battery_power", "grid_power", "load_power", "battery_soc"):
                args = {"device": key, "key": signal, "start": iso(lo), "end": iso(hi)}
                left = endpoint(old, "history_range", "/api/v1/history/range", args)
                right = endpoint(new, "history_range", "/api/v1/history/range", args)
                source = Counter()
                for p in right["points"]:
                    source[str(p.pop("ingest_source"))] += 1
                assert left == right, (did, signal)
                history_samples += len(right["points"])
                emit("RAW_HISTORY_MATCH", {"device_id": did, "key": signal, "sources": source})

            stamps = sorted({r["observed_at_utc"] for k, r in b.items()
                             if k in ("pv_power", "load_power", "pv1_power") and r["observed_at_utc"]})
            assert stamps
            for at in stamps:
                for mode in ("exact", "prior"):
                    args = {"at": iso(at), "mode": mode}
                    left = endpoint(old, "parallel_archive_frame", "/api/v1/parallel/frame", args)
                    right = endpoint(new, "parallel_archive_frame", "/api/v1/parallel/frame", args)
                    counts = Counter()
                    for item in right["devices"]:
                        for sample in item["values"].values():
                            assert "ingest_source" in sample
                            state = sample.pop("archive_evidence_state")
                            assert state in {"recorded", "missing_or_mismatched", "legacy_or_other"}
                            counts[state] += 1
                            if mode == "exact":
                                sample.pop("ingest_source")
                    assert left == right, (mode, at)
                    states.update(counts)
                    frames += 1
                    emit("ARCHIVE_FRAME_MATCH", {"mode": mode, "at": at, "states": counts})

        emit("ARCHIVE_SUMMARY", {"requests": frames, "states": states,
                                "raw_history_samples": history_samples})
        assert states["recorded"] > 0 and not states["missing_or_mismatched"], states
        emit("MYSQL_PERFORMANCE", {"selects": len(timings), "total_sql_ms": round(sum(timings), 3),
                                   "maximum_select_ms": round(max(timings), 3),
                                   "elapsed_seconds": round(monotonic()-started, 3)})
        print("V97_16_4B_MYSQL_ACCEPTANCE=PASS", flush=True)
    finally:
        try:
            db.rollback()
        finally:
            db.close()


if __name__ == "__main__":
    main()
