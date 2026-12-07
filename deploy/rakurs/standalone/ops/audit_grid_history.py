#!/usr/bin/env python3
"""Read-only grid telemetry path audit. Run as the RAKURS web account."""
from datetime import timedelta
from decimal import Decimal
import json
import os
from urllib.parse import urlencode

from standalone.app import app, one, rows, parallel_registered_devices, history_range
from standalone.energy_integral_audit import select_bindings, query_common_points


def report_values(label, values):
    total = len(values)
    good = [Decimal(str(v)) for v in values if v is not None]
    print(json.dumps(dict(source=label,total=total,valid=len(good),
                          missing=total-len(good),positive=sum(v>0 for v in good),
                          negative=sum(v<0 for v in good),zero=sum(v==0 for v in good),
                          minimum=str(min(good)) if good else None,
                          maximum=str(max(good)) if good else None),
                     ensure_ascii=False), flush=True)


def utc(t):
    return t.isoformat(timespec="microseconds")+"Z"


def main():
    assert os.environ.get("RAKURS_MYSQL_REQUIRE_TLS") == "1"
    with app.app_context():
        now = one("SELECT UTC_TIMESTAMP(6) AS utc")["utc"]
        end = now-timedelta(seconds=60)
        devices = parallel_registered_devices()
        selected = select_bindings(rows,devices,common_only=True)
        for did in (1,2):
            binding=selected.get((did,"grid"))
            if binding is None:
                print(f"GRID_BINDING_MISSING slot={did}",flush=True)
                continue
            print(f"GRID_BINDING slot={did} field={binding['field_key']} unit={binding['unit']}",flush=True)
            stream=query_common_points(rows,binding,end-timedelta(hours=1),end,now)
            report_values(f"verified_native_grid_slot_{did}_1h",[v for _,v in stream])
        for hours in (1,24):
            q=urlencode(dict(net=1,method="aligned-v1",grid="utc5",key="grid_power",
                             start=utc(end-timedelta(hours=hours)),end=utc(end)))
            with app.test_request_context("/api/v1/history/range?"+q):
                response=history_range()
                r=response.get_json()
                buckets=r.get("buckets",[])
                print(f"ALIGNED_{hours}H status={response.status_code} state={r.get('state')} origin={r.get('history_origin','live')} buckets={len(buckets)} coverage_pct={r.get('coverage_pct')}",flush=True)
                for ch in ("pv","load","battery","grid"):
                    report_values(f"aligned_{ch}_{hours}h",[b.get("channels",{}).get(ch,{}).get("mean_kw") for b in buckets])
        print("GRID_PATH_AUDIT_COMPLETE=YES",flush=True)


if __name__ == "__main__":
    main()
