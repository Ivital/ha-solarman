#!/usr/bin/env python3
"""Read-only production verification of live paired evidence and MPPT archive."""
import json
from datetime import datetime, timezone
from urllib.parse import urlencode

from standalone.app import app, collector_health, parallel_snapshot, parallel_archive_frame


def emit(label, value):
    print(label, json.dumps(value, ensure_ascii=False, default=str), flush=True)


with app.app_context():
    health=collector_health()
    emit("COLLECTOR", {k:health.get(k) for k in ("enabled","worker_online","collector_active")})
    with app.test_request_context("/api/v1/parallel/snapshot?paired=1"):
        payload=parallel_snapshot().get_json()
    p=payload.get("paired_snapshot") or {}
    b=p.get("provisional_balance") or {}
    emit("PAIRED", {k:p.get(k) for k in ("state","capture_layout","first_at","at","span_seconds","core_span_seconds","pair_skew_seconds","battery_bms_skew_seconds","wire_verified")})
    emit("FRAME_COUNT", len(p.get("frame_ids") or []))
    emit("BALANCE", {k:b.get(k) for k in ("state","reason","first_at","at","span_seconds","grid_source","totals","residual")})
    emit("BATTERY", {k:(p.get("battery") or {}).get(k) for k in ("state","power_w","current_a")})
    keys=("pv_power","load_power","grid_power","battery_power","battery_soc","battery_current","battery_soh","bms_soc","bms_voltage")
    stamps=[]
    for d in payload.get("devices",[]):
        values=d.get("values") or {}
        emit("SLOT_"+str(d.get("slot_no")), {k:{n:(values.get(k) or {}).get(n) for n in ("value_decimal","observed_at_utc","quality","register_verified")} for k in keys})
        t=(values.get("pv_power") or {}).get("observed_at_utc")
        if t: stamps.append(t)
    if stamps:
        at=max(stamps)
        for mode in ("exact","prior"):
            with app.test_request_context("/api/v1/parallel/frame?"+urlencode(dict(group="mppt",at=at,mode=mode))):
                report=parallel_archive_frame().get_json()
            emit("MPPT_"+mode.upper(),{str(d.get("slot_no")):{k:{"v":v.get("value_decimal"),"at":v.get("observed_at_utc"),"lag_us":v.get("cursor_lag_us")} for k,v in d.get("values",{}).items()} for d in report.get("devices",[])})
    print("V105_LIVE_AUDIT_COMPLETE=YES",flush=True)
