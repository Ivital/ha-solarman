#!/usr/bin/env python3
"""Compare counter scope hypotheses on identical, completely covered hours.

Read-only diagnostic; no scope is automatically promoted to a physical fact.
Individual counter increments are compared to their own branch power integral,
the peer branch, the gross branch sum and the signed net site estimate.
"""
import argparse
import json
from datetime import datetime, timedelta
from decimal import Decimal as D
from collections import defaultdict
from time import monotonic

from standalone import counter_estimates as ce
from standalone.energy_integral_audit import select_bindings, query_common_points, COUNTERS
from standalone.energy_common_window import estimate_window, KEYS


def compare_hour(readings, power):
    if power.get("covered_seconds") != D(3600) or not power.get("branches") or not power.get("net"):
        return {}
    results = {}
    for key, (channel, direction) in COUNTERS.items():
        a, b = (readings.get((slot, key), {}) for slot in (1, 2))
        if not ce.complete(a) or not ce.complete(b):
            continue
        k = direction + "_kwh"
        p1, p2 = (power["branches"][str(slot)][channel][k] for slot in (1, 2))
        net = power["net"][channel][k]
        v1, v2 = (D(str(r["value"])) for r in (a, b))
        results[key] = dict(counter1=v1, counter2=v2, branch1=p1, branch2=p2,
                            branch_gross=p1+p2, site_net=net,
                            errors=dict(slot1_local=abs(v1-p1), slot2_local=abs(v2-p2),
                                        slot1_site=abs(v1-net), slot2_site=abs(v2-net),
                                        sum_gross=abs(v1+v2-p1-p2), sum_net=abs(v1+v2-net)),
                            states=[a["state"], b["state"]])
    return results


def main():
    from standalone.app import app, open_db, rows, one, parallel_registered_devices, profile_bounds, archive_signal_evidence
    from flask import g
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=lambda v: datetime.strptime(v, "%Y-%m-%d"))
    args = parser.parse_args()
    def emit(label, value):
        print(label, json.dumps(value, default=str, ensure_ascii=False), flush=True)
    with app.app_context():
        devices = parallel_registered_devices()
        buckets = profile_bounds(args.date, "day")
        requests = [(slot, key) for slot in (1, 2) for key in ce.COUNTERS]
        cutoff, readings, errors = ce.load_estimates(open_db, archive_signal_evidence, devices, requests, buckets)
        emit("COUNTER_ERRORS", {str(k):v for k,v in errors.items()})
        if errors:
            raise RuntimeError("Incomplete counter query")
        lo, hi = buckets[0][0], buckets[-1][1]
        if hi > cutoff:
            raise ValueError("Choose a completed calendar day")
        db = open_db()
        try:
            g.mysql = db
            with db.cursor() as cur:
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            selected = select_bindings(rows, devices, common_only=True)
            if set(selected) != set(KEYS):
                raise RuntimeError("Missing power bindings")
            streams = {key:query_common_points(rows, binding, lo, hi, cutoff) for key,binding in selected.items()}
            emit("POWER_STREAM_ROWS", {str(key):len(value) for key,value in streams.items()})
            summary = defaultdict(lambda: defaultdict(D))
            balances = defaultdict(D)
            matched = 0
            for i,(a,b,label,local_key) in enumerate(buckets):
                power = estimate_window(streams,a,b)
                items = compare_hour({k:v[i] for k,v in readings.items()},power)
                for key,row in items.items():
                    s=summary[key]
                    s["hours"] += 1
                    for k in ("counter1","counter2","branch1","branch2","branch_gross","site_net"):
                        s[k] += row[k]
                    for k,v in row["errors"].items():
                        s[k+"_absolute_error_kwh"] += v
                    emit("HOUR_COUNTER", {"hour":local_key,"key":key,**row})
                if set(items) == set(COUNTERS):
                    matched += 1
                    def residual(v):
                        return v["pv_energy_total"]+v["grid_import_total"]+v["battery_discharge_total"]-v["load_energy_total"]-v["grid_export_total"]-v["battery_charge_total"]
                    for method in ("primary","secondary","branch_sum","power_net"):
                        vals={}
                        for k,r in items.items():
                            vals[k]=(r["site_net"] if method=="power_net" else r["counter1"]+r["counter2"] if k=="pv_energy_total" or method=="branch_sum" else r["counter1"] if method=="primary" else r["counter2"])
                        e=residual(vals)
                        balances[method+"_signed_kwh"]+=e
                        balances[method+"_absolute_kwh"]+=abs(e)
                    emit("COMMON_HOUR", {"hour":local_key,"power_covered_seconds":power["covered_seconds"]})
                else:
                    emit("EXCLUDED_COMMON_HOUR", {"hour":local_key,"power_covered_seconds":power["covered_seconds"],"counter_channels":len(items)})
            for k,v in summary.items():
                emit("SCOPE_SUMMARY", {"key":k,**v})
            emit("SAME_HOURS_BALANCE", {"hours":matched,**balances})
            emit("SCOPE_CERTIFIED", False)
        finally:
            try:
                db.rollback()
            finally:
                g.pop("mysql",None)
                db.close()
    print("RAKURS_V106_SCOPE_AUDIT=PASS",flush=True)


if __name__ == "__main__":
    main()
