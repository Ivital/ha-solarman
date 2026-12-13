"""One login, independent live and closed-day checks. No control endpoints."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import re
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from manual_rakurs_v166_battery import battery, battery_day
from manual_rakurs_v173_derived import BASE, check, emit, main, num

KYIV = ZoneInfo("Europe/Kyiv")
HOUR = timedelta(hours=1)
STEP = timedelta(minutes=5)
SCOPES = ("native_branch_sum", "master_external_ct")
TOL = D(".000001")


def utc(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    check(stamp.tzinfo is not None, "naive time")
    return stamp.astimezone(timezone.utc)


def bounds(day):
    return tuple(datetime.combine(d, datetime.min.time(), KYIV).astimezone(timezone.utc)
                 for d in (day, day+timedelta(days=1)))


def energy(row):
    channels = row["channels"]
    def signed(key):
        reading = channels[key]
        pos, neg = (num(reading[k]) for k in ("positive_kwh","negative_kwh"))
        check(min(pos,neg)>=0 and (key not in ("pv","load") or neg==0), "directions")
        return pos-neg
    data = {k:signed(k) for k in ("pv","load","grid","battery","generator")}
    check(abs(data["pv"]+data["grid"]+data["generator"]+data["battery"]-data["load"]-num(row["residual_kwh"]))<=TOL, "bucket balance")
    return data


def counter_values(row):
    c = {k:num(v) for k,v in row["channels"].items()}
    check(min(c.values())>=0 and row["balance"]["seconds"]==3600, "counter interval")
    result = dict(pv=c["pv_energy_total"], load=c["load_energy_total"],
                  grid=c["grid_import_total"]-c["grid_export_total"],
                  battery=c["battery_discharge_total"]-c["battery_charge_total"],
                  generator=c["generator_energy_total"])
    check(abs(result["pv"]+result["grid"]+result["generator"]+result["battery"]-result["load"]-num(row["balance"]["residual_kwh"]))<=TOL,
          "counter balance")
    return result


def reconcile(day, history, rollup, counters):
    lo, hi = bounds(day)
    check(history["method"]==rollup["method"]=="site_common_utc5_barrier_v2" and
          rollup["schema"]=="rakurs-site-daily-rollup-v2" and history["generator_source"]=="master_only"
          and history["source_signature"]==rollup["source_signature"]
          and re.fullmatch("[0-9a-f]{64}",history["source_signature"]), "history source")
    check(counters["method"]=="site_counter_calendar_v1" and counters["generator_reverse_measured"] is False
          and counters["counter_scope"]=="branch_gross_sum_hypothesis", "counter contract")
    check(utc(history["start"])==utc(rollup["first"])==lo and utc(history["end"])==utc(rollup["last"])==hi
          and counters["date"]==rollup["date"]==day.isoformat(), "day bounds")
    check(all(d["aggregation_verified"] is False and d["physical_loss_verified"] is False
              for d in (history,rollup,counters)), "physical claims")
    grouped = {}
    for scope in SCOPES:
        a,b = (doc["scenarios"][scope] for doc in (history,rollup))
        check(a["state"]==b["state"]=="estimated" and num(a["covered_seconds"])>0, "coverage "+scope)
        buckets = a["buckets"]
        check(len(buckets)==(hi-lo)//STEP, "bucket count")
        full, covered, residual = {}, D(0), D(0)
        for i,r in enumerate(buckets):
            t=lo+i*STEP
            check(utc(r["start"])==t and utc(r["end"])==t+STEP, "UTC step")
            seconds=num(r["covered_seconds"])
            check(0<=seconds<=300 and r["state"]==("full" if seconds==300 else "partial" if seconds else "missing"),
                  "support")
            if not seconds:
                check(r["residual_kwh"] is None, "missing residual")
                continue
            values=energy(r)
            covered+=seconds
            residual+=num(r["residual_kwh"])
            if seconds==300:
                full[t]=values
        for key in ("incoming_kwh","outgoing_kwh","residual_kwh","covered_seconds","excluded_seconds"):
            check(abs(num(a[key])-num(b[key]))<=TOL,"rollup "+scope+" "+key)
        for channel in ("pv","load","battery","grid","generator"):
            for key in ("positive_kwh","negative_kwh"):
                check(abs(num(a["totals"][channel][key])-num(b["totals"][channel][key]))<=TOL,
                      "rollup "+scope+" "+channel+" "+key)
        check(abs(covered-num(a["covered_seconds"]))<=TOL and abs(residual-num(a["residual_kwh"]))<=TOL,
              "support/residual totals")
        grouped[scope]=full
        emit("SITE_DAY",date=day.isoformat(),scope=scope,full=len(full),expected=len(buckets),
             covered_s=covered,residual_kwh=residual,rollup_match=True,origin=history.get("history_origin","raw"))
    # Both grid interpretations and both counter scopes use identical whole hours.
    hours = [counters["scenarios"][k]["hours"] for k in ("master_only","branch_sum")]
    check(all(len(rows)==(hi-lo)//HOUR for rows in hours), "counter count")
    matched, estimated, differences = [], 0, {}
    for i,rows in enumerate(zip(*hours)):
        t=lo+i*HOUR
        check(all(utc(r["start"])==t and utc(r["end"])==t+HOUR for r in rows), "counter axis")
        if not all(r["state"] in ("estimated","exact") for r in rows):
            continue
        steps=[t+j*STEP for j in range(12)]
        if not all(x in full for full in grouped.values() for x in steps):
            continue
        master, both = map(counter_values,rows)
        check(all(master[k]==both[k] for k in ("pv","load","grid","battery")) and
              both["generator"]>=master["generator"], "GEN scopes")
        sums={s:{k:sum(full[x][k] for x in steps) for k in master} for s,full in grouped.items()}
        for k in ("pv","load","battery","generator"):
            check(abs(sums[SCOPES[0]][k]-sums[SCOPES[1]][k])<=TOL, "shared stream "+k)
        delta={k:master[k]-sums[SCOPES[0]][k] for k in master}
        delta["grid_vs_master_ct"]=master["grid"]-sums[SCOPES[1]]["grid"]
        delta["gen_counter_slot2"]=both["generator"]-master["generator"]
        for k,v in delta.items():
            differences[k]=differences.get(k,D(0))+v
        estimated+=int(any(r["state"]=="estimated" for r in rows))
        matched.append(t.isoformat())
    emit("SITE_COUNTERS",hours=len(matched),calendar_hours=len(hours[0]),estimated_hours=estimated,
         starts_utc=matched,counter_minus_integral_kwh={k:round(v,6) for k,v in differences.items()} or None,
         generator_counter_reverse_measured=False,physical_verified=False)
    check(matched, "no complete common hour")
    return len(matched)


def archive(page):
    day=datetime.now(KYIV).date()-timedelta(days=1)
    lo,hi=bounds(day)
    def get(path, **params):
        result=page.context.request.get(BASE+"/api/v1/"+path, params=params, max_redirects=0,timeout=20000)
        check(result.status==200, path+" HTTP "+str(result.status))
        payload=result.json()
        check(payload.get("scenarios"), path+" "+str(payload.get("reason","no scenarios")))
        return payload
    date=day.isoformat()
    reconcile(day,get("parallel/site-history",start=lo.isoformat(),end=hi.isoformat()),
              get("parallel/site-rollup",date=date,period="day"),
              get("energy/balance",date=date,period="day",method="site-counter-v1"))


def live(page,responses,route):
    page.goto(BASE+"/#/"+route)
    box=page.locator('.phase-diagnostics[data-batch^="v100p_"]')
    box.wait_for(state="attached",timeout=12000)
    batch,lines=box.evaluate("""el=>[el.dataset.batch,Object.fromEntries(
        [...el.querySelectorAll('[data-site-metric]')].map(x=>[x.dataset.siteMetric,x.textContent]))]""")
    for response in reversed(list(responses)):
        if parse_qs(urlsplit(response.url).query).get("site")!=["1"]:
            continue
        data=response.json()
        pair=data.get("paired_snapshot") or {}
        if pair.get("batch_id")==batch:
            break
    else:
        raise ValueError("no matching site packet")
    check(data["data_source"]=="mysql" and pair["capture_layout"]=="wide_v100" and
          pair["wire_verified"] is True and pair["core_state"]=="available" and
          pair["state"]=="available" and len(set(pair["frame_ids"]))==4, "source")
    check(data["site_measurement"]["batch_id"]==batch, "site identity")
    balance=pair["provisional_balance"] if route=="load" else pair["topology_balance"]
    check(balance["state"]=="available" and balance["physical_verified"] is False,"balance source")
    if route=="grid":
        check(balance["generator_source"]=="master_only" and balance["sign_verified"] is False,"GEN source")
    def value(slot,n):
        d=pair["devices"][slot-1]
        f=d["fields"][f"p3_{n:04d}"]
        check(d["device_id"]==slot and f["unit"]=="W" and f["frame_id"]==pair["frame_ids"][slot-1]
              and f["observed_at_utc"]==balance["first_at" if slot==1 else "at"]
              and re.fullmatch("[0-9a-f]{64}",f["mapping_revision"]), "field provenance")
        return num(f["value"])/1000
    def total(n):
        return value(1,n)+value(2,n)
    def numbers(key):
        return [num(x.replace(",",".").replace("−","-")) for x in
                re.findall(r"([−+-]?\d+(?:,\d+)?) кВт",lines[key])]
    def parity(key,expected):
        actual=numbers(key)
        check(len(actual)==len(expected) and all(abs(x-y)<=D(".0005") for x,y in zip(actual,expected)),
              key+" DOM mismatch")
        emit("SITE_DOM",route=route,batch=batch,metric=key,kw=actual)
    if route=="load":
        phases=[total(n) for n in range(208,211)]
        parity("office",[*phases,total(211),sum(phases)-total(211)])
    else:
        native=D(0)
        for slot in (1,2):
            fields=pair["devices"][slot-1]["fields"]
            keys=[n for n in (168,184) if fields.get(f"p3_{n:04d}",{}).get("signal_key")=="grid_power"]
            check(len(keys)==1,"native grid mapping")
            native+=value(slot,keys[0])
        ct,gen=value(1,179),value(1,219)
        parity("grid",[native,ct,gen])
        fixed=total(220)+total(156)+gen-total(211)
        residuals=[fixed+native,fixed+ct]
        for scope,want in zip(("native","master_ct"),residuals):
            check(num(balance["scenarios"][scope]["residual"])==want,scope+" API residual")
        parity("balance",residuals)
    return pair


def accept(page,responses):
    failures=[]
    failed=[]
    def trace(response):
        path=urlsplit(response.url).path
        if path in ("/api/v1/status","/api/v1/parallel","/api/v1/parallel/snapshot","/api/v1/battery/analytics"):
            emit("HTTP",path=path,status=response.status)
    page.on("response",trace)
    page.on("requestfailed",lambda r:failed.append(urlsplit(r.url).path))
    for name,run in (("battery",lambda:battery(page,responses,include_day=False)),("day",lambda:battery_day(page)),
                     ("grid",lambda:live(page,responses,"grid")),("load",lambda:live(page,responses,"load")),
                     ("archive",lambda:archive(page))):
        try:
            run()
        except Exception as exc:
            failures.append(name)
            detail=str(exc)[:160] if isinstance(exc,(KeyError,ValueError)) else type(exc).__name__
            evidence={}
            if responses:
                try:
                    latest=responses[-1].json().get("paired_snapshot") or {}
                    evidence={k:latest.get(k) for k in ("state","reason","core_state","first_at","batch_id","read_attempts")}
                except Exception:
                    evidence={"state":"response_body_unavailable"}
            emit("REVIEW",stage=name,detail=detail,failed_paths=failed[-6:],snapshots=len(responses),last_pair=evidence)
        failed.clear()
    check(not failures,"review "+",".join(failures))


if __name__=="__main__":
    main(accept)
