#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
cd "$HOME/deye-monitoring-src"
SHA=31d0e678828327a58c8116c4df20c1d4ac774dc4
test "$(git rev-parse HEAD)" = "$SHA"
test "$(git rev-parse origin/main)" = "$SHA"
REPORT="$HOME/RAKURS-V170-MPPT-INTEGRAL-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
trap 'rc=$?; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
for f in app.py energy_integral_audit.py paired_snapshot.py pv_profile.py; do
    git show "$SHA:deploy/rakurs/standalone/$f" | sudo cmp - "/opt/rakurs/standalone/$f"
done
sudo -u rakurs env PYTHONPATH=/opt/rakurs PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret timeout 40s /var/lib/rakurs/.venv/bin/python -B - <<'PY'
import json
from collections import Counter
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from time import monotonic
from zoneinfo import ZoneInfo
from standalone import app as web, pv_profile as pv, energy_integral_audit as ea
from standalone.paired_snapshot import physical_pair
def emit(k,v): print(k,json.dumps(v,ensure_ascii=False,default=str),flush=True)
day=datetime.now(ZoneInfo("Europe/Kyiv")).date()-timedelta(days=1)
buckets=web.profile_bounds(datetime.combine(day,datetime.min.time()),"day")
lo,hi=buckets[0][0],buckets[-1][1]
top=pv.topology_summary(pv.load_topology())
active=[t for t in top["trackers"] if t["strings"]>0]
with web.app.app_context():
    devices=web.parallel_registered_devices()
    pair=physical_pair(devices)
    assert pair is not None
    db=web.open_db()
    started=monotonic()
    try:
        with db.cursor() as c: c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            remaining=20-(monotonic()-started)
            if remaining<=0 or not sql.startswith("SELECT "): raise TimeoutError("Read budget")
            with db.cursor() as c:
                c.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(min(3500,max(1,int(remaining*1000))))+") */ "+sql[7:],args)
                return list(c.fetchall())
        cutoff=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        bindings=query("SELECT b.device_id,b.field_id,b.mapping_revision,b.signal_id,b.rule_json,b.start_address,b.word_count,b.serial_number AS source_serial,f.field_key,f.unit,sg.signal_key FROM rakurs_decoder_bindings b JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number JOIN rakurs_modbus_fields f ON f.id=b.field_id LEFT JOIN rakurs_signals sg ON sg.id=b.signal_id WHERE b.enabled=1 AND b.function_code=3 AND b.device_id IN (1,2) AND f.field_key IN ('p3_0221','p3_0222') ORDER BY b.device_id,f.field_key")
        emit("DATE",day)
        streams={}
        totals={}
        for t in active:
            slot,mppt=t["slot"],t["mppt"]
            key=(slot,mppt)
            matches=[b for b in bindings if b["device_id"]==slot and b["field_key"]==f"p3_{220+mppt:04d}" and b["signal_key"]==f"pv{mppt}_power" and b["unit"]=="W" and b["source_serial"]==pair[slot]["serial_number"] and b["start_address"]==671+mppt]
            if len(matches)!=1:
                emit("MPPT_BINDING_MISSING",{"slot":slot,"mppt":mppt,"eligible_bindings":len(matches)})
                continue
            b=matches[0]
            points=ea.query_common_points(query,b,lo,hi,cutoff,strict_span=True)
            streams[key]=points
            hours=[]
            for a,z,_,label in buckets:
                v=ea.integrate(points,a,z,nonnegative=True)
                hours.append(v["positive"] if v is not None else None)
            totals[key]=hours
            good=[v for v in hours if v is not None]
            energy=sum(good,Decimal(0)) if good else None
            emit("MPPT_INTEGRAL",{"slot":slot,"mppt":mppt,"field":b["field_key"],"mapping_revision":b["mapping_revision"],"rows":len(points),"invalid_barriers":sum(not v.is_finite() for _,v in points),"covered_hours":len(good),"expected_hours":len(buckets),"estimated_kwh":energy,"specific_kwh_kwp":energy/Decimal(str(t["kwp"])) if energy is not None else None,"missing_hours":[buckets[i][3] for i,v in enumerate(hours) if v is None]})
        common=[i for i in range(len(buckets)) if len(totals)==len(active) and all(h[i] is not None for h in totals.values())]
        emit("COMMON_MPPT",{"covered_hours":len(common),"expected_hours":len(buckets),"estimated_kwh":sum((h[i] for i in common for h in totals.values()),Decimal(0)) if common else None,"integration_gap_seconds":ea.MAX_POWER_GAP,"physical_energy_verified":False})
    finally:
        db.rollback()
        db.close()
    # Existing counter comparison requires exact hour boundaries. Record why
    # those windows fail without relaxing the contract or fabricating values.
    raw=web.hourly_counter_batch_rows([(d["id"],["pv_energy_total"]) for d in devices],buckets)
    by={(r["device_id"],int(r["bucket"])):r for r in raw}
    for d in devices:
        states=Counter()
        samples=[]
        for i,(a,z,_,label) in enumerate(buckets):
            r=by.get((d["id"],i))
            reading=web.profile_reading(r,a,z)
            states[reading["status"]]+=1
            if r and reading["status"]=="partial" and len(samples)<3:
                samples.append({"hour":label,"first_offset_s":(r["first_at"]-a).total_seconds(),"last_offset_s":(z-r["last_at"]).total_seconds(),"max_gap_s":reading.get("max_gap_seconds")})
        emit("COUNTER_BOUNDARY_DIAGNOSTICS",{"slot":d["slot_no"],"states":dict(states),"examples":samples})
print("MYSQL_WRITES=0")
print("MODBUS_COMMANDS_SENT=0")
print("EXTERNAL_PROVIDER_REQUESTS=0")
print("MPPT_INTEGRAL_INVENTORY=COMPLETE")
PY
