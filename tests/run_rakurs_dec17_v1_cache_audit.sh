#!/usr/bin/env bash
# Read-only comparison of the aligned V1 graph cache with current MySQL history.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 0 ]]
systemctl show rakurs-history-cache.service -p ActiveState -p Result
systemctl show rakurs-history-cache.timer -p ActiveState -p NextElapseUSecMonotonic
runuser -u rakurs -- env \
 PYTHONPATH=/opt/rakurs RAKURS_DB_USER=rakurs_web \
 RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
 RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret \
 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
 RAKURS_HISTORY_CACHE_FILE=/var/cache/rakurs-history/history.sqlite3 \
 /var/lib/rakurs/.venv/bin/python -B -P -u - <<'PY'
import json
from datetime import datetime,timedelta,timezone
from standalone import app as web
from standalone.common_power_history import load_history
from standalone.history_cache import connect,metadata,restored_bucket
from standalone.history_materialized import tick
lo=datetime(2026,12,16,23,40)
hi=lo+timedelta(minutes=30)
def emit(tag,**kw):print(tag,json.dumps(kw,default=str,ensure_ascii=False),flush=True)
with web.app.app_context():
    devices=web.parallel_registered_devices()
    raw=load_history(web.open_db,devices,lo,hi,aligned=True,utc_grid=True)
    cache=connect("/var/cache/rakurs-history/history.sqlite3",readonly=True)
    try:
        sig=metadata(cache)
        rows=cache.execute("SELECT tick,refreshed,payload FROM cache_bucket WHERE tick>=? AND tick<? ORDER BY tick",(tick(lo),tick(hi))).fetchall()
    finally:cache.close()
    by_tick={k:(ts,restored_bucket(json.loads(p))) for k,ts,p in rows}
    emit("CACHE_SIGNATURE",match=sig==raw["source_signature"],rows=len(rows))
    stale=0
    for b in raw["buckets"]:
        item=by_tick.get(tick(b["start"]))
        equal=item is not None and item[1]==b and sig==raw["source_signature"]
        stale+=not equal
        emit("V1_CACHE_COMPARE",start=b["start"],end=b["end"],raw_state=b["state"],
             cached_state=item[1]["state"] if item else None,
             cached_refresh=datetime.fromtimestamp(item[0],timezone.utc) if item else None,
             raw_covered=b["covered_seconds"],cached_covered=item[1]["covered_seconds"] if item else None,
             equal=equal)
    for start,end in ((datetime(2026,12,16,22),datetime(2026,12,17,1)),(lo,hi)):
        with web.app.test_request_context("/api/v1/history/range",query_string={
             "key":"load_power","net":"1","method":"aligned-v1","grid":"utc5",
             "start":start.isoformat()+"Z","end":end.isoformat()+"Z"}):
            p=web.history_range().get_json()
        focus=[b for b in p.get("buckets",[]) if lo<=datetime.fromisoformat(b["start"].replace("Z","+00:00")).replace(tzinfo=None)<hi]
        emit("V1_API_COMPARE",start=start,end=end,origin=p.get("history_origin"),state=p.get("state"),
             buckets=len(focus),states=[b["state"] for b in focus],
             null_power=sum(any(x["mean_kw"] is None for x in b["channels"].values()) for b in focus))
    emit("CACHE_AUDIT",different=stale,expected=6,mode="read_only")
print("MYSQL_WRITES=0")
print("SQLITE_WRITES=0")
PY
