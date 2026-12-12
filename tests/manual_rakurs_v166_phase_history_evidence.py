"""Read-only V166 historical phase evidence; bounded sample, not compliance."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from statistics import median
import json
import re
from time import perf_counter


def emit(label, data):
    print(label, json.dumps(data, ensure_ascii=False, default=str), flush=True)


def run():
    from standalone.app import app, rows, parallel_registered_devices
    from standalone.paired_snapshot import load_paired_snapshot, physical_pair
    from standalone.site_measurement import GROUPS, phase_report, reading, same_frame

    began = perf_counter()
    reads = 0

    def select(sql, params=()):
        nonlocal reads
        if not sql.lstrip().upper().startswith("SELECT "):
            raise RuntimeError("audit allows SELECT only")
        reads += 1
        return rows(sql, params)

    with app.app_context():
        devices = parallel_registered_devices()
        if physical_pair(devices) is None:
            raise RuntimeError("commissioned pair unavailable")
        # Fixed inventory query, no history table scan or equipment request.
        inventory = select(
            "SELECT f.field_key,f.field_name,f.group_name,f.unit,f.registers_json,"
            "b.device_id,b.start_address,b.enabled,b.mapping_revision "
            "FROM rakurs_modbus_fields f LEFT JOIN rakurs_decoder_bindings b "
            "ON b.field_id=f.id AND b.device_id IN (1,2) ORDER BY f.field_key,b.device_id"
        )
        wanted = set()
        addresses = set()
        for phases, total, primary, alternate in GROUPS.values():
            wanted.update((*phases, total))
            addresses.update((*primary, *alternate))
        wanted.update("p3_%04d" % n for n in range(162, 176))
        wanted.update("p3_%04d" % n for n in range(185, 191))
        wanted.update("p3_%04d" % n for n in range(201, 204))
        pattern = re.compile(r"zero[\s_-]*export|export[\s_-]*limit|feed[\s_-]*in|"
                             r"load.*current|ups.*current|output.*current|ct.*current",
                             re.I)
        for row in inventory:
            reg = row.get("registers_json")
            if isinstance(reg, str):
                try:
                    reg = json.loads(reg)
                except ValueError:
                    reg = []
            reg = reg if isinstance(reg, list) else []
            label = " ".join(str(row.get(k) or "") for k in
                             ("field_key", "field_name", "group_name"))
            if (row["field_key"] in wanted or
                    any(isinstance(n, int) and n in addresses for n in reg) or
                    pattern.search(label)):
                emit("CATALOG", {**row, "registers_json": reg})

        # 24 independent historical reference times, every 15 minutes.
        # Loader independently verifies raw wire data, mapping and frame provenance.
        # No missing time is replaced by a different selected window.
        anchor = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=2)
        seen = set()
        rejected = Counter()
        groups = defaultdict(list)
        pui = defaultdict(list)
        overlaps = defaultdict(list)
        alternatives = defaultdict(list)
        for index in range(24):
            cutoff = anchor - timedelta(minutes=15 * (23-index))
            report = load_paired_snapshot(select, devices, cutoff, site_fields=True)
            state = report.get("state")
            batch = report.get("batch_id")
            if state != "available" or report.get("wire_verified") is not True:
                rejected[str(state)] += 1
                emit("WINDOW", {"cutoff_utc": cutoff, "state": state, "batch": batch})
                continue
            if not batch or batch in seen:
                rejected["duplicate_or_missing_batch"] += 1
                continue
            seen.add(batch)
            emit("WINDOW", {"cutoff_utc": cutoff, "state": "wire_verified",
                            "batch": batch, "at_utc": report["at"]})
            for device in report["devices"]:
                slot = device["device_id"]
                fields = device["fields"]
                raw = {r["address"]: r for r in report.get("raw_diagnostics", [])
                       if r["device_id"] == slot}
                for name, (_, _, primary, alternate) in GROUPS.items():
                    item = phase_report(fields, name)
                    if item["same_frame"]:
                        values = tuple(r["value"] for r in item["phases"])
                        groups[(slot, name)].append((values, item["total"]["value"],
                                                    item["phase_residual_w"]))
                    a = [raw.get(n) for n in primary]
                    b = [raw.get(n) for n in alternate]
                    if same_frame(a+b):
                        av = tuple(r["uint16"] for r in a)
                        bv = tuple(r["uint16"] for r in b)
                        alternatives[(slot, name)].append(
                            (av == bv, av, bv))
                voltage = [reading(fields, "p3_%04d" % n, "V")
                           for n in range(162, 165)]
                for name, current_base in (("internal_ct", 170), ("external_ct", 173)):
                    phase_keys = GROUPS[name][0]
                    for i, key in enumerate(phase_keys):
                        p = reading(fields, key, "W")
                        u = voltage[i]
                        c = reading(fields, "p3_%04d" % (current_base+i), "A")
                        if same_frame([p, u, c]):
                            apparent = abs(u["value"] * c["value"])
                            pui[(slot, name, i+1)].append(
                                (abs(p["value"])-apparent, apparent))
                for a, b in (("output", "ups"), ("load_consumption", "ups"),
                             ("load_consumption", "output")):
                    keys = [*GROUPS[a][0], GROUPS[a][1], *GROUPS[b][0], GROUPS[b][1]]
                    records = [reading(fields, k, "W") for k in keys]
                    if same_frame(records):
                        vals = [r["value"] for r in records]
                        overlaps[(slot, a, b)].append(
                            (tuple(vals[:4]) == tuple(vals[4:]),
                             abs(vals[3]-vals[7]), any(v != 0 for v in vals)))
        for slot in (1, 2):
            for name in GROUPS:
                data = groups[(slot, name)]
                diffs = [abs(r[2]) for r in data]
                phases = []
                for i in range(3):
                    col = [r[0][i] for r in data]
                    phases.append({"phase": i+1, "negative": sum(v<0 for v in col),
                                   "zero": sum(v==0 for v in col),
                                   "positive": sum(v>0 for v in col),
                                   "min_w": min(col, default=None),
                                   "max_w": max(col, default=None)})
                deviations = []
                for values, _, _ in data:
                    magnitudes = [abs(v) for v in values]
                    mean = sum(magnitudes)/Decimal(3)
                    if mean:
                        deviations.append(max(abs(v-mean) for v in magnitudes)*100/mean)
                emit("PHASE_GROUP", {"slot": slot, "group": name,
                    "complete": len(data), "selected_verified_batches": len(seen),
                    "max_abs_residual_w": max(diffs, default=None),
                    "median_abs_residual_w": median(diffs) if diffs else None,
                    "opposite_sign_samples": sum(min(v)<0<max(v) for v,_,_ in data),
                    "max_magnitude_deviation_pct": max(deviations, default=None),
                    "phases": phases, "sign_verified": False})
                alt = alternatives[(slot, name)]
                emit("ALTERNATIVE_RAW_WORDS", {"slot": slot, "group": name,
                    "complete": len(alt), "equal": sum(r[0] for r in alt),
                    "nonzero_equal": sum(r[0] and any(r[1]) for r in alt),
                    "encoding_equivalence_verified": False})
            for name in ("internal_ct", "external_ct"):
                for phase in (1, 2, 3):
                    data = pui[(slot, name, phase)]
                    emit("PUI_DIAGNOSTIC", {"slot": slot, "group": name, "phase": phase,
                        "complete": len(data), "zero_apparent": sum(s==0 for _,s in data),
                        "max_abs_p_minus_apparent_w": max((d for d,_ in data), default=None),
                        "abs_p_above_ui_count": sum(d>0 for d,_ in data),
                        "physical_calibration_verified": False})
            for a, b in (("output","ups"), ("load_consumption","ups"),
                         ("load_consumption","output")):
                data = overlaps[(slot,a,b)]
                emit("GROUP_OVERLAP", {"slot": slot, "first": a, "second": b,
                    "complete": len(data), "equal": sum(x for x,_,_ in data),
                    "equal_nonzero": sum(x and nz for x,_,nz in data),
                    "max_abs_total_difference_w": max((d for _,d,_ in data), default=None),
                    "same_physical_boundary_verified": False})
        emit("AUDIT_SUMMARY", {"requested_windows": 24, "wire_verified_unique": len(seen),
              "rejected": dict(rejected), "selects_in_wrapper": reads,
              "elapsed_s": round(perf_counter()-began, 3),
              "sampling_only": True, "continuous_zero_export_compliance": "NOT_ESTABLISHED",
              "external_ct_physical_source": "slot_1_operator_report",
              "physical_direction_verified": False})
        print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0")
        if not seen:
            raise RuntimeError("no verified historical batches")
        print("PHASE_HISTORY_EVIDENCE_CAPTURE=PASS")


if __name__ == "__main__":
    run()
