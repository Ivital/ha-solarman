#!/usr/bin/env python3
"""V166 #194 commissioning audit: voltage-report states and covered load energy.

Not a calibrated outage recorder. No claims of upstream physical interruption,
no inferred zero from missing samples, no database writes or Modbus I/O.
"""
import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
import json
import os
import pwd
import subprocess
import sys
from time import monotonic
from zoneinfo import ZoneInfo

VOLTAGE_KEYS = ("p3_0162", "p3_0163", "p3_0164")
SIGNAL_KEYS = ("grid_l1_voltage", "grid_l2_voltage", "grid_l3_voltage")
MAX_GAP = 120
LOW_V = D(20)
PRESENT_V = D(180)
STATES = ("all_low", "all_present", "mixed_or_intermediate", "unknown")


def bootstrap():
    account = pwd.getpwnam("rakurs")
    if os.geteuid() == 0:
        pid = int(subprocess.check_output(
            ["systemctl","show","rakurs-standalone.service","-p","MainPID","--value"],
            text=True).strip())
        if pid <= 0 or os.stat(f"/proc/{pid}").st_uid != account.pw_uid:
            raise RuntimeError("Expected active web account")
        allowed = {"RAKURS_DB_USER","RAKURS_DB_PASSWORD_FILE","RAKURS_MYSQL_REQUIRE_TLS",
                   "RAKURS_MYSQL_CA_FILE","RAKURS_SESSION_SECRET_FILE"}
        env = {}
        with open(f"/proc/{pid}/environ","rb") as stream:
            for entry in stream.read().split(b"\0"):
                key,sep,value = entry.partition(b"=")
                if sep and key.decode() in allowed:
                    env[key.decode()] = value.decode()
        if not all(env.get(k) for k in ("RAKURS_DB_USER","RAKURS_DB_PASSWORD_FILE","RAKURS_MYSQL_CA_FILE")) or env.get("RAKURS_MYSQL_REQUIRE_TLS") != "1":
            raise RuntimeError("Required TLS web environment incomplete")
        for key in allowed:
            os.environ.pop(key,None)
        os.environ.update(env)
        os.environ["HOME"] = account.pw_dir
        os.initgroups(account.pw_name,account.pw_gid)
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)
    if os.geteuid() != account.pw_uid or os.environ.get("RAKURS_MYSQL_REQUIRE_TLS") != "1":
        raise RuntimeError("Expected RAKURS TLS web account")
    sys.path.insert(0,"/opt/rakurs")
    sys.dont_write_bytecode=True


def voltage_frames(streams):
    """Union timestamps including failed readings; require one physical frame."""
    frames={}
    for idx,rows in enumerate(streams):
        for row in rows:
            stamp=row["t"]
            fields=frames.setdefault(stamp,{})
            if idx in fields:
                fields[idx]=None
                continue
            v=row.get("v")
            fid=row.get("frame_id")
            value=D(str(v)) if v is not None else D("NaN")
            fields[idx]=(fid,value) if fid is not None and value.is_finite() and value>=0 else None
    result=[]
    for t,fields in sorted(frames.items()):
        entries=[fields.get(i) for i in range(3)]
        if any(r is None for r in entries) or len({r[0] for r in entries})!=1:
            state="unknown"
        else:
            values=[r[1] for r in entries]
            state=("all_low" if max(values)<=LOW_V else "all_present" if min(values)>=PRESENT_V
                   else "mixed_or_intermediate")
        result.append((t,state))
    return result


def calculate(voltages,loads,lo,hi):
    """Conservative same-state brackets, no transition interpolation.

    Voltage states are screening classes at slot 1 terminals, not utility
    outages. Energy estimates use bounded linear interpolation of both
    verified load streams on their exact common covered segments.
    """
    from standalone.energy_integral_audit import seconds
    from standalone.energy_common_window import _SegmentCursor
    if not lo<hi<=lo+timedelta(hours=6):
        raise ValueError("Expected bounded six-hour audit")
    if len(loads)!=2 or any(any(b[0]<=a[0] for a,b in zip(s,s[1:])) for s in [voltages,*loads]):
        raise ValueError("Expected unique ordered streams")
    from bisect import bisect_right
    times=[t for t,_ in voltages]
    cursors=[_SegmentCursor(s,[t for t,_ in s],True) for s in loads]
    knots=sorted({lo,hi}|{t for stream in [voltages,*loads] for t,_ in stream if lo<t<hi})
    totals={s:{"seconds":D(0),"load_covered_seconds":D(0),"load_kwh":None} for s in STATES}
    episodes=[]
    for left,right in zip(knots,knots[1:]):
        state="unknown"
        i=bisect_right(times,left)-1
        if 0<=i<len(times)-1:
            t,a=voltages[i];u,b=voltages[i+1]
            if right<=u and seconds(u-t)<=MAX_GAP and a==b and a in STATES:
                state=a
        duration=seconds(right-left)
        total=totals[state]
        total["seconds"]+=duration
        if episodes and episodes[-1]["state"]==state and episodes[-1]["end"]==left:
            episode=episodes[-1]
            episode["end"]=right
        else:
            episode={"state":state,"start":left,"end":right,"load_covered_seconds":D(0),"load_kwh":None}
            episodes.append(episode)
        # Unknown voltage time is not assigned to any outage energy total.
        if state=="unknown":
            continue
        pairs=[c.pair(left,right) for c in cursors]
        if any(p is None for p in pairs):
            continue
        energy=sum((a+b for a,b in pairs),D(0))*duration/7200
        for target in (total,episode):
            target["load_covered_seconds"]+=duration
            target["load_kwh"]=(target["load_kwh"] if target["load_kwh"] is not None else D(0))+energy
    for total in totals.values():
        total["load_uncovered_seconds"]=total["seconds"]-total["load_covered_seconds"]
    assert sum(t["seconds"] for t in totals.values())==seconds(hi-lo)
    return {"start":lo,"end":hi,"states":totals,"episode_counts":dict(Counter(e["state"] for e in episodes)),
            "all_low_episodes":[e for e in episodes if e["state"]=="all_low"],
            "voltage_observation_counts":dict(Counter(state for _,state in voltages)),
            "physical_outage_verified":False,"aggregation_verified":False}


def bindings(query,devices):
    from standalone.paired_snapshot import physical_pair
    pair=physical_pair(devices)
    if pair is None:
        raise ValueError("Unverified physical pair")
    rows=query(
        "SELECT b.device_id,b.field_id,b.mapping_revision,b.signal_id,b.rule_json,"
        "b.start_address,b.word_count,b.serial_number AS source_serial,f.field_key,f.unit,sg.signal_key "
        "FROM rakurs_decoder_bindings b JOIN rakurs_devices d ON d.id=b.device_id "
        "AND d.serial_number=b.serial_number JOIN rakurs_modbus_fields f ON f.id=b.field_id "
        "LEFT JOIN rakurs_signals sg ON sg.id=b.signal_id "
        "WHERE b.enabled=1 AND b.function_code=3 AND b.device_id IN (1,2) "
        "AND (f.field_key='p3_0211' OR (b.device_id=1 AND f.field_key IN (%s,%s,%s))) "
        "ORDER BY b.device_id,f.field_key",VOLTAGE_KEYS)
    out={}
    required={(1,k) for k in VOLTAGE_KEYS}|{(1,"p3_0211"),(2,"p3_0211")}
    for b in rows:
        key=(b["device_id"],b["field_key"])
        if key not in required or key in out or b["source_serial"]!=pair[key[0]]["serial_number"] or not b["mapping_revision"]:
            raise ValueError("Invalid or ambiguous source binding")
        field=key[1]
        expected=("W","load_power") if field=="p3_0211" else ("V",SIGNAL_KEYS[VOLTAGE_KEYS.index(field)])
        if (b["unit"],b["signal_key"])!=expected:
            raise ValueError("Unexpected binding signal or unit: "+str(key))
        out[key]=b
    if set(out)!=required:
        raise ValueError("Missing voltage or load bindings")
    return out


def voltage_rows(query,b,lo,hi,cutoff):
    from standalone.verified_decode import binding_span
    from standalone.energy_integral_audit import MAX_COMMON_ROWS
    start=b["start_address"]
    # Preserve invalid field samples as explicit barriers; require a unique
    # matching frame ID across all phase samples, not only an equal timestamp.
    sql=("SELECT s.observed_at_utc AS t,s.value_decimal AS v,CASE WHEN "
         "s.quality='good' AND s.ingest_source='rakurs_verified_decoder' THEN ("
         "SELECT MAX(f.id) FROM rakurs_decoded_evidence e "
         "JOIN rakurs_modbus_frames f ON f.id=e.frame_id AND f.poll_id=e.poll_id "
         "AND f.device_id=e.device_id AND f.captured_at_utc=e.observed_at_utc "
         "JOIN rakurs_modbus_poll_runs p ON p.id=e.poll_id AND p.device_id=e.device_id "
         "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
         "WHERE e.device_id=s.device_id AND e.field_id=s.field_id "
         "AND e.observed_at_utc=s.observed_at_utc AND e.mapping_revision=%s AND e.signal_id <=> %s "
         "AND f.function_code=3 AND f.status='ok' AND p.quality='good' AND p.slave_id=e.device_id "
         "AND p.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
         "AND p.transport IN ('gateway','modbus-tcp') AND p.status='complete' "
         "AND p.request_count=p.response_count AND p.response_count>0 AND p.exception_count=0 "
         "AND f.start_address<=%s AND f.start_address+f.requested_count>=%s "
         "HAVING COUNT(DISTINCT f.id)=1) ELSE NULL END AS frame_id "
         "FROM rakurs_modbus_field_samples s WHERE s.device_id=%s AND s.field_id=%s "
         "AND s.observed_at_utc BETWEEN %s AND %s ORDER BY s.observed_at_utc LIMIT %s")
    data=query(sql,(b["mapping_revision"],b["signal_id"],start,start+binding_span(b),
                    b["device_id"],b["field_id"],lo-timedelta(seconds=MAX_GAP),
                    min(hi+timedelta(seconds=MAX_GAP),cutoff),MAX_COMMON_ROWS+1))
    if len(data)>MAX_COMMON_ROWS:
        raise ValueError("Voltage row budget exceeded")
    return data


def audit_day(day):
    from standalone.app import app,open_db,parallel_registered_devices
    from standalone.energy_integral_audit import query_common_points
    zone=ZoneInfo("Europe/Kyiv")
    opening=datetime.combine(day,datetime.min.time(),zone)
    lo=opening.astimezone(timezone.utc).replace(tzinfo=None)
    end=(opening+timedelta(days=1)).astimezone(timezone.utc).replace(tzinfo=None)
    with app.app_context():
        devices=parallel_registered_devices()
        while lo<end:
            hi=min(lo+timedelta(hours=6),end)
            db=open_db()
            began=monotonic()
            try:
                with db.cursor() as cur:
                    cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                def query(sql,args=()):
                    left=15-(monotonic()-began)
                    if left<=0:raise TimeoutError("Audit window budget")
                    if not sql.startswith("SELECT "):raise ValueError("Expected SELECT")
                    with db.cursor() as cur:
                        cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(min(3000,max(1,int(left*1000))))+") */ "+sql[7:],args)
                        return list(cur.fetchall())
                cutoff=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
                if end>cutoff:raise ValueError("Select a completed Kyiv calendar day")
                selected=bindings(query,devices)
                voltage=[voltage_rows(query,selected[(1,k)],lo,hi,cutoff) for k in VOLTAGE_KEYS]
                loads=[query_common_points(query,selected[(slot,"p3_0211")],lo,hi,cutoff,strict_span=True) for slot in (1,2)]
                result=calculate(voltage_frames(voltage),loads,lo,hi)
                if monotonic()-began>15:raise TimeoutError("Audit window budget")
                result.update(source_cutoff_utc=cutoff,elapsed_ms=round((monotonic()-began)*1000,2),
                              sources=[{"slot":k[0],"field":k[1],"unit":b["unit"],"mapping_revision":b["mapping_revision"],"start_address":b["start_address"]} for k,b in sorted(selected.items())],
                              voltage_rows=[len(s) for s in voltage],load_rows=[len(s) for s in loads])
                print("OUTAGE_WINDOW",json.dumps(result,default=str,ensure_ascii=False),flush=True)
            finally:
                try:db.rollback()
                finally:db.close()
            lo=hi


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day",type=date.fromisoformat,default=None)
    args=parser.parse_args()
    bootstrap()
    day=args.day or datetime.now(ZoneInfo("Europe/Kyiv")).date()-timedelta(days=1)
    print("OUTAGE_AUDIT_CONTRACT",json.dumps({"day":str(day),"voltage_slot":1,"low_v":str(LOW_V),
        "present_v":str(PRESENT_V),"max_gap_seconds":MAX_GAP,"physical_outage_verified":False,
        "load_scope":"branch_sum_hypothesis","transition_policy":"unknown","time_zone":"UTC"},ensure_ascii=False),flush=True)
    audit_day(day)
    print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nV166_194_OUTAGE_AUDIT=PASS",flush=True)


if __name__=="__main__":
    main()
