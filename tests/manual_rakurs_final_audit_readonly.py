"""Read-only live verification for the final audit batch (A04, B14, B15, B24).

SELECT only, READ ONLY session; nothing is written to MySQL, caches or files.
Run as the rakurs user with this checkout first on PYTHONPATH, for example:

  sudo -u rakurs env PYTHONPATH=/tmp/rakurs-audit-final/deploy/rakurs \
      RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
      /var/lib/rakurs/.venv/bin/python -B /tmp/rakurs-audit-final/tests/manual_rakurs_final_audit_readonly.py 2026-12-26

Arguments: closed Kyiv days (YYYY-MM-DD), default yesterday; --scan-days N for the B24 scan (default 7).
"""
import argparse
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from time import perf_counter
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Europe/Kyiv")


def midnight(day):
    return datetime.combine(day, datetime.min.time()).replace(tzinfo=ZONE).astimezone(timezone.utc).replace(tzinfo=None)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("days", nargs="*", type=date.fromisoformat)
    parser.add_argument("--scan-days", type=int, default=7)
    args = parser.parse_args()
    from standalone import app as m, counter_estimates as ce, temporal_alignment as ta
    from standalone import energy_integral_audit as eia, common_power_history as cph
    from standalone.common_load_profile import hourly_profile
    original = m.open_db

    def open_db(*, read_timeout=6):
        db = original(read_timeout=180)
        with db.cursor() as cur:
            cur.execute("SET SESSION MAX_EXECUTION_TIME=120000")
            cur.execute("SET SESSION TRANSACTION READ ONLY")
        return db
    open_db.statement_ms = 120000
    db = open_db()

    def query(sql, params=()):
        if not sql.lstrip().upper().startswith(("SELECT", "WITH")):
            raise ValueError("read-only tool: SELECT only")
        with db.cursor() as cur:
            cur.execute(sql, params)
            return list(cur.fetchall())

    devices = m.parallel_registered_devices(read_rows=query)
    if len(devices) != 2:
        sys.exit("Expected two registered inverters")
    today = datetime.now(ZONE).date()
    days = args.days or [today - timedelta(days=1)]
    if any(d >= today for d in days):
        sys.exit("Only closed days")
    print("# devices", [(d["slot_no"], d["id"]) for d in devices], "days", [d.isoformat() for d in days])

    for day in days:
        lo, hi = midnight(day), midnight(day + timedelta(days=1))
        buckets = tuple((lo + timedelta(hours=i), lo + timedelta(hours=i + 1)) for i in range(int((hi - lo).total_seconds() // 3600)))
        now = query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        print(f"\n######## {day} ({lo:%m-%d %H:%M} … {hi:%m-%d %H:%M} UTC)")

        # B15: power streams with joined-away invalid rows (old) vs explicit barriers (new).
        selected = eia.select_bindings(query, devices, common_only=True)
        result = {}
        for strict in (False, True):
            t = perf_counter()
            streams, nan, slow = {}, 0, []
            for key, b in sorted(selected.items()):
                s = perf_counter()
                streams[key] = eia.query_common_points(query, b, lo, hi, now, strict_span=strict)
                slow.append((perf_counter() - s, key, len(streams[key])))
                nan += sum(1 for _, v in streams[key] if not v.is_finite())
            elapsed = perf_counter() - t
            history = cph.build_history(streams, lo, hi, utc_grid=True)
            full = [b for b in history["buckets"] if b["state"] == "full"]
            office = sum((b["office_load"]["mean_kw"] * D(300) / D(3600) for b in history["buckets"]
                          if b["office_load"]["state"] == "full"), D(0))
            load = sum((b["channels"]["load"]["positive_kwh"] or D(0) for b in full), D(0))
            result[strict] = history
            print(f"B15 {'strict ' if strict else 'default'}: {elapsed:6.1f} s, NaN-бар'єрів {nan}, "
                  f"покриття 8 потоків {float(history['coverage_pct']):.2f} %, повних 5-хв {len(full)}, "
                  f"навантаження (8 потоків) {load:.3f} кВт·год, офіс (2 гілки) {office:.3f} кВт·год")
            print("     найповільніші потоки:", ", ".join(f"{k[0]}/{k[1]} {sec:.1f}s ({n})" for sec, k, n in sorted(slow, reverse=True)[:3]))
        lost = [(a["start"], a["state"], b["state"]) for a, b in zip(result[False]["buckets"], result[True]["buckets"]) if a["state"] != b["state"]]
        print(f"B15 різниця станів 5-хв інтервалів: {len(lost)}", lost[:6])

        # B14: heatmap qualification, joined (old) vs strict commissioned families (new).
        members = tuple((slot, key) for slot in (1, 2) for key in ce.COUNTERS)
        t = perf_counter()
        _, old, old_err = ce.load_estimates(open_db, None, devices, members, buckets, minute_boundaries=True)
        t_old = perf_counter() - t
        t = perf_counter()
        _, new, new_err = ce.load_estimates(open_db, None, devices, members, buckets, site_counters=True)
        t_new = perf_counter() - t
        print(f"B14 читання: старий {t_old:.1f} с {old_err or ''}, строгий {t_new:.1f} с {new_err or ''}")
        for member in members:
            a, b = old[member], new[member]
            diff = [(i, x["state"], y["state"]) for i, (x, y) in enumerate(zip(a, b))
                    if x["state"] != y["state"] or x.get("value") != y.get("value")]
            total = lambda rows: sum((r["value"] for r in rows if r.get("value") is not None), D(0))
            if diff or total(a) != total(b):
                print(f"  {member}: годин з різницею {len(diff)}, Σ старий {total(a):.2f}, Σ строгий {total(b):.2f}", diff[:4])
        print("B14 решта потоків: однакові стани й значення")

        # A04: Office two-branch hourly mean vs both load counters on the SAME complete hours.
        hours = {h["start"]: h["mean_kw"] for h in hourly_profile(result[True])["hours"]}
        counter = {}
        for i, (a, _) in enumerate(buckets):
            vals = [new[(slot, "load_energy_total")][i] for slot in (1, 2)]
            if all(v["state"] in ("exact", "estimated") for v in vals):
                counter[a] = sum((v["value"] for v in vals), D(0))
        common = sorted(set(hours) & set(counter))
        if common:
            p, c = sum((hours[h] for h in common), D(0)), sum((counter[h] for h in common), D(0))
            worst = max(common, key=lambda h: abs(hours[h] - counter[h]))
            print(f"A04 спільних повних годин {len(common)}: інтеграл потужності {p:.3f}, лічильники {c:.3f} кВт·год, "
                  f"нев'язка {p - c:+.3f} ({(p - c) * 100 / c if c else 0:+.2f} %); найбільша {worst:%H}:00 UTC {hours[worst] - counter[worst]:+.3f}")
        else:
            print("A04: немає годин з повним покриттям обох джерел")

    # B24: counter steps faster than the physical bound, last N days, plain archive samples.
    print(f"\n######## B24 скан {args.scan_days} діб (межі кВт: {ce.RATE_LIMIT_KW})")
    end = datetime.now(timezone.utc).replace(tzinfo=None)
    start = end - timedelta(days=args.scan_days)
    for d in devices:
        for key in ce.COUNTERS + ("generator_energy_total",):
            rows, t = [], start
            while t < end:
                stop = min(t + timedelta(days=1), end)
                rows += query("SELECT m.observed_at_utc AS t,m.value_decimal AS v FROM rakurs_signals s "
                              "STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY) ON m.device_id=%s AND m.signal_id=s.id "
                              "AND m.observed_at_utc BETWEEN %s AND %s WHERE s.signal_key=%s AND m.quality='good' "
                              "AND m.value_decimal IS NOT NULL ORDER BY m.observed_at_utc", (d["id"], t, stop - timedelta(microseconds=1), key))
                t = stop
            hits, changed = [], rows[0]["t"] if rows else None
            for a, b in zip(rows, rows[1:]):
                dt = int((b["t"] - a["t"]).total_seconds() * 1000000)
                if dt <= 0 or dt > ta.MAX_COUNTER_GAP_SECONDS * 1000000 or D(b["v"]) < D(a["v"]):
                    changed = b["t"]
                    continue
                since = int((b["t"] - changed).total_seconds() * 1000000)   # from the last change of value
                if ta.implausible_step(D(a["v"]), D(b["v"]), since, ce.RATE_LIMIT_KW.get(key)):
                    hits.append((b["t"], D(b["v"]) - D(a["v"]), since / 1e6))
                if D(b["v"]) != D(a["v"]):
                    changed = b["t"]
            label = f"slot {d['slot_no']} {key:24}"
            print(f"  {label} відліків {len(rows):6}, стрибків понад межу (від останньої зміни) {len(hits)}",
                  "; ".join(f"{t:%m-%d %H:%M:%S} +{v:.1f} кВт·год за {s:.0f} с" for t, v, s in hits[:3]))
    db.close()


if __name__ == "__main__":
    main()
