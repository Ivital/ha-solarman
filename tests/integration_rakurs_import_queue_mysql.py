"""Real MySQL queue acceptance in a disposable Docker container only.

Run via tests/run_rakurs_import_queue_mysql.sh. No production credentials.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
import os
import sys
from threading import Barrier

import pymysql

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/rakurs"))
from standalone import import_jobs as queue

PORT = int(os.environ["RAKURS_TEST_MYSQL_PORT"])
PASSWORD = os.environ["RAKURS_TEST_MYSQL_PASSWORD"]
BATCH = "a"*64
PLAN = "b"*64
DAY = date(2025, 1, 1)


def connect():
    return pymysql.connect(host="127.0.0.1", port=PORT, user="root",
                           password=PASSWORD, database="rakurs",
                           autocommit=False, connect_timeout=5, read_timeout=10,
                           write_timeout=10)


def call(fn, *args, **kwargs):
    db = connect()
    try:
        return fn(db, *args, **kwargs)
    finally:
        db.close()


def execute(sql, params=()):
    db = connect()
    try:
        with db.cursor() as c:
            c.execute(sql, params)
            rows = c.fetchall() if c.description else None
        db.commit()
        return rows
    finally:
        db.close()


def reject(fn, *args, **kw):
    try:
        call(fn, *args, **kw)
    except ValueError:
        return
    raise AssertionError("Expected rejection: " + fn.__name__)


def main():
    execute("INSERT INTO rakurs_import_batches (sha256,filename,options_json,user_id,"
            "row_count,created_utc) VALUES (%s,'fixture.jsonl','[]',7,1,UTC_TIMESTAMP(6))",
            (BATCH,))
    reject(queue.enqueue, BATCH, 8)
    assert call(queue.enqueue, BATCH, 7) == ("audit", "queued")
    assert call(queue.enqueue, BATCH, 7) == ("audit", "queued")
    barrier = Barrier(2)
    def concurrent_claim():
        barrier.wait(timeout=10)
        return call(queue.claim)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: concurrent_claim(), range(2)))
    claims = [r for r in results if r is not None]
    assert len(claims) == 1, results
    _, phase, _, token = claims[0]
    reject(queue.finish, BATCH, phase, "c"*64, True, plan=PLAN)
    assert call(queue.finish, BATCH, phase, token, True, plan=PLAN) == ("approval", "waiting")
    reject(queue.approve, BATCH, 8, PLAN)
    reject(queue.approve, BATCH, 7, "c"*64)
    call(queue.approve, BATCH, 7, PLAN)
    _, phase, _, abandoned = call(queue.claim)
    assert phase == "apply"
    execute("UPDATE rakurs_import_jobs SET lease_until_utc=UTC_TIMESTAMP(6)-INTERVAL 1 SECOND "
            "WHERE batch_sha256=%s", (BATCH,))
    _, phase, _, token = call(queue.claim)
    assert phase == "verify"
    reject(queue.finish, BATCH, "apply", abandoned, True)
    assert call(queue.finish, BATCH, phase, token, True) == ("plan_refresh", "queued")
    _, phase, _, token = call(queue.claim)
    assert call(queue.finish, BATCH, phase, token, True, days=[DAY]) == ("refresh", "queued")
    completed = []
    while (step := call(queue.claim_step, BATCH)) is not None:
        day, subsystem, token = step
        success = subsystem != "mppt"
        state = call(queue.finish_step, BATCH, day, subsystem, token, success,
                     error=None if success else "FIXTURE_FAILURE")
        completed.append(subsystem)
    assert set(completed) == set(queue.SUBSYSTEMS)
    assert state == "failed"
    assert call(queue.retry, BATCH, 7) == "refresh"
    day, subsystem, token = call(queue.claim_step, BATCH)
    assert subsystem == "mppt"
    assert call(queue.finish_step, BATCH, day, subsystem, token, True) == "done"
    assert call(queue.claim_step, BATCH) is None
    assert call(queue.claim) is None
    assert execute("SELECT phase,state FROM rakurs_import_jobs WHERE batch_sha256=%s",
                   (BATCH,)) == (("complete","done"),)
    assert execute("SELECT subsystem,attempt FROM rakurs_import_job_steps WHERE batch_sha256=%s "
                   "ORDER BY subsystem", (BATCH,)) == tuple(
                       (s, 2 if s == "mppt" else 1) for s in queue.SUBSYSTEMS)
    print("MYSQL_QUEUE_CONCURRENT_CLAIM=PASS")
    print("MYSQL_QUEUE_STALE_LEASE_AND_APPLY_RECOVERY=PASS")
    print("MYSQL_QUEUE_FAILED_STEP_ONLY_RETRY=PASS")
    print("MYSQL_QUEUE_DISPOSABLE_ACCEPTANCE=PASS")


if __name__ == "__main__":
    main()
