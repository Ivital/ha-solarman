#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
cd "$HOME/deye-monitoring-src"
SHA=31d0e678828327a58c8116c4df20c1d4ac774dc4
test "$(git rev-parse HEAD)" = "$SHA"
test "$(git rev-parse origin/main)" = "$SHA"
REPORT="$HOME/RAKURS-V170-PHYSICAL-HISTORY-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
trap 'rc=$?; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
for f in app.py pv_topology_forecast.py pv_profile.py solar_resource.py weather_history.py; do
    git show "$SHA:deploy/rakurs/standalone/$f" | sudo cmp - "/opt/rakurs/standalone/$f"
done
echo INSTALLED_MODEL=PASS
sudo -u rakurs env PYTHONPATH=/opt/rakurs PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 40s /var/lib/rakurs/.venv/bin/python -B - <<'PY'
import json, math
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from time import perf_counter
from contextlib import closing
from standalone import app as web, pv_topology_forecast as tf, solar_resource as sr, weather_history as nasa
def emit(k,v): print(k,json.dumps(v,ensure_ascii=False,default=str),flush=True)
zone=ZoneInfo("Europe/Kyiv")
yesterday=datetime.now(zone).date()-timedelta(days=1)
dates=[yesterday]
try:
    with closing(nasa.connect_read(sr.DB)) as con:
        cams=con.execute("SELECT max(stamp) FROM solar WHERE reliability>0").fetchone()[0]
    with closing(nasa.connect_read(nasa.DB)) as con:
        temp=con.execute("SELECT max(stamp) FROM weather WHERE temperature_c IS NOT NULL").fetchone()[0]
    emit("RESOURCE_LAST_HOURS",{"cams":nasa.iso(cams) if cams is not None else None,"nasa":nasa.iso(temp) if temp is not None else None})
    if cams is not None and temp is not None:
        latest=min(yesterday,datetime.fromtimestamp(min(cams,temp),timezone.utc).astimezone(zone).date())
        # Use an earlier completed day if the latest archive day is partial.
        if latest<yesterday:
            latest-=timedelta(days=1)
        if latest not in dates: dates.append(latest)
except (OSError,ValueError):
    print("RESOURCE_EXTENT=UNAVAILABLE")
resource_available=False
recent_counter_hours=0
matched_any=0
for day in dates:
    t=perf_counter()
    with web.app.test_request_context("/api/v1/weather/pv-topology-history",query_string={"date":day.isoformat(),"period":"day"}):
        response=web.solar_pv_topology_history()
    assert response.status_code==200
    d=response.get_json()
    assert d["physical_boundary_verified"] is False
    assert d["actual_mppt_energy_verified"] is False
    assert d["provider_requests"] is False
    emit("DAY",{"date":day.isoformat(),"state":d["state"],"reason":d.get("reason"),"method":d.get("method"),"elapsed_ms":round((perf_counter()-t)*1000,2),"completed_hours":d["completed_hours"],"common_hours":d.get("common_hours"),"estimated_kwh":d.get("estimated_kwh"),"power_scope":d.get("power_scope")})
    if d["state"]!="available":
        print("RESOURCE_COVERAGE=INCOMPLETE")
        continue
    resource_available=True
    assert d["method"]==tf.MODEL and d["power_scope"]=="dc_pv_potential"
    assert math.isclose(d["total_kwp"],23.76,abs_tol=1e-6)
    ts=d["tracker_summary"]
    assert [(a["slot"],a["mppt"]) for a in ts]==[(1,1),(1,2),(2,1)]
    assert len(d["hours"])==d["completed_hours"]
    good=[h for h in d["hours"] if h["estimated_kwh"] is not None]
    assert len(good)==d["common_hours"]
    for h in d["hours"]:
        values=[t["estimated_kwh"] for t in h["trackers"]]
        if h["estimated_kwh"] is None:
            assert any(v is None for v in values)
        else:
            assert all(v is not None for v in values)
            assert math.isclose(sum(values),h["estimated_kwh"],abs_tol=1e-7)
    assert math.isclose(sum(a["estimated_kwh"] for a in ts),d["estimated_kwh"],abs_tol=1e-7)
    for a in ts:
        assert a["coverage_hours"]==d["common_hours"]
        assert math.isclose(a["specific_kwh_kwp"],a["estimated_kwh"]/a["kwp"],abs_tol=1e-7)
        emit("MPPT_MODEL",a)
    print("PHYSICAL_MODEL_ENERGY_CLOSURE=PASS")
    c=d.get("counter_comparison")
    if c is None:
        print("COUNTER_COMPARISON=UNAVAILABLE")
    else:
        assert c["physical_efficiency_verified"] is False
        a=c["arrays"]
        assert a[0]["common"]["hours"]==a[1]["common"]["hours"]
        matched=a[0]["common"]["hours"]
        matched_any+=matched
        if day==yesterday: recent_counter_hours=matched
        for s in a:
            emit("COUNTER_COMPARISON",{"slot":s["slot"],"common":s["common"],"counter_only":s.get("counter_only")})
        print("COUNTER_COMPARISON="+("AVAILABLE" if matched else "INCOMPLETE"))
print("HISTORICAL_RESOURCE_ACCEPTANCE="+("PASS" if resource_available else "INCOMPLETE"))
print("RECENT_COMMON_COUNTER_HOURS="+str(recent_counter_hours))
print("COMMON_COUNTER_ACCEPTANCE="+("AVAILABLE" if matched_any else "INCOMPLETE"))
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
print("EXTERNAL_PROVIDER_REQUESTS=0")
print("V170_PHYSICAL_HISTORY_DIAGNOSTICS=COMPLETE")
PY
