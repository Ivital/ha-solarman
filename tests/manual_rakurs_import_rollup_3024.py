"""Production read-only diagnostic for import rollup SQL 3024. No deployment."""
import hashlib
import json
import os
from datetime import date, timedelta
from pathlib import Path
from time import monotonic

from standalone.energy_rollup_refresh import environment, READER

os.environ.update(environment(READER))

import pymysql
from standalone.app import app, conn, open_db, parallel_registered_devices
from standalone import energy_integral_audit as audit, site_history
from standalone.energy_period_rollup import utc_midnight

DAYS = tuple(date(2026, 12, d) for d in range(6, 10))
TABLES = ("rakurs_modbus_field_samples", "rakurs_decoded_evidence",
          "rakurs_modbus_frames", "rakurs_modbus_poll_runs",
          "rakurs_modbus_poll_fingerprints")


def emit(label, payload):
    print(label, json.dumps(payload, default=str, sort_keys=True), flush=True)


def plan_summary(node, path=""):
    if isinstance(node, list):
        for i, child in enumerate(node):
            yield from plan_summary(child, f"{path}/{i}")
    elif isinstance(node, dict):
        if "table_name" in node:
            keys = ("table_name", "access_type", "key", "possible_keys",
                    "used_key_parts", "ref", "rows_examined_per_scan",
                    "rows_produced_per_join", "filtered", "using_index")
            yield {"path": path, **{k: node[k] for k in keys if k in node}}
        for key, value in node.items():
            if isinstance(value, (dict, list)):
                yield from plan_summary(value, f"{path}/{key}")


def mysql_code(error):
    return error.args[0] if error.args else "unknown"


def select(db, sql, args=()):
    if not sql.startswith("SELECT "):
        raise ValueError("SELECT required")
    with db.cursor() as cur:
        cur.execute("SELECT /*+ MAX_EXECUTION_TIME(1500) */ " + sql[7:], args)
        return list(cur.fetchall())


def inspect_stream(db, day, key, binding, cutoff):
    lo = utc_midnight(day)
    hi = min(utc_midnight(day + timedelta(days=1)), cutoff)
    meta = {"day": day.isoformat(), "slot": key[0], "channel": key[1],
            "field_id": binding["field_id"], "signal_id": binding["signal_id"]}
    def query(sql, args):
        if not sql.startswith("SELECT "):
            raise ValueError("SELECT required")
        with db.cursor() as cur:
            t = monotonic()
            try:
                cur.execute("EXPLAIN FORMAT=JSON SELECT /*+ MAX_EXECUTION_TIME(1500) */ "
                            + sql[7:], args)
                plan = json.loads(next(iter(cur.fetchone().values())))
                emit("EXPLAIN", {**meta, "ms": round((monotonic()-t)*1000, 1),
                                 "tables": list(plan_summary(plan))})
            except pymysql.MySQLError as e:
                emit("EXPLAIN_ERROR", {**meta, "mysql_code": mysql_code(e)})
        return select(db, sql, args)

    started = monotonic()
    try:
        points = audit.query_common_points(query, binding, lo, hi, cutoff,
                                          strict_span=True)
        emit("STREAM", {**meta, "state": "PASS",
                        "elapsed_ms": round((monotonic()-started)*1000, 1),
                        "rows": len(points),
                        "rejected": sum(not v.is_finite() for _, v in points)})
        return True
    except pymysql.MySQLError as e:
        emit("STREAM", {**meta, "state": "FAIL",
                        "elapsed_ms": round((monotonic()-started)*1000, 1),
                        "mysql_code": mysql_code(e)})
        return False


def main():
    for module in (audit, site_history):
        path = Path(module.__file__)
        emit("RUNTIME", {"module": module.__name__, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    with app.app_context():
        db = conn()
        with db.cursor() as cur:
            cur.execute("START TRANSACTION READ ONLY")
        try:
            devices = parallel_registered_devices()
        finally:
            db.rollback()

    db = open_db()
    failures = 0
    try:
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME=1500")
            cur.execute("START TRANSACTION READ ONLY")
            for table in TABLES:
                try:
                    cur.execute("SHOW INDEX FROM " + table)
                    emit("INDEX", {"table": table, "keys": [
                        {k: row.get(k) for k in ("Key_name", "Seq_in_index",
                         "Column_name", "Cardinality", "Non_unique", "Visible")}
                        for row in cur.fetchall()]})
                except pymysql.MySQLError as e:
                    emit("INDEX_ERROR", {"table": table, "mysql_code": mysql_code(e)})
        db.rollback()
        for day in DAYS:
            with db.cursor() as cur:
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            try:
                cutoff = select(db, "SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
                bindings = audit.select_bindings(lambda sql, args: select(db, sql, args),
                                                 devices, common_only=True, site_balance=True)
                site_history.source_signature(devices, bindings)
                for key, binding in sorted(bindings.items()):
                    if not inspect_stream(db, day, key, binding, cutoff):
                        failures += 1
            finally:
                db.rollback()
    finally:
        db.close()
    emit("AUDIT_SUMMARY", {"streams": len(DAYS)*10, "failed_streams": failures,
                           "mysql_writes": 0, "modbus_commands": 0})
    print("ROLLUP_3024_AUDIT=COMPLETE", flush=True)


if __name__ == "__main__":
    main()
