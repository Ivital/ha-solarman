"""Derived MPPT hourly energy; MySQL source, strict evidence and common hours.

Only complete hours are integrated; no counter allocation, interpolation across
invalid evidence or gaps >120s, or physical meter certification. Writes are
confined to the dedicated derived table via the isolated rollup writer.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal as D
from pathlib import Path
from time import monotonic
from .energy_integral_audit import query_common_points,integrate,MAX_POWER_GAP
from .energy_period_rollup import utc_midnight,ZONE
from .energy_rollup_refresh import READER,WRITER,invoke
from .paired_snapshot import physical_pair
from .pv_profile import topology_summary,validate_topology

TABLE="rakurs_mppt_daily_rollups_v1"
SCHEMA="rakurs-mppt-daily-rollup-v1"
METHOD="verified_mppt_power_integral_full_hour_v1"
FIELDS={1:("p3_0221",672,"pv1_power"),2:("p3_0222",673,"pv2_power")}

def active_trackers(topology):
    return [t for t in topology_summary(topology)["trackers"] if t["strings"]>0]

def bindings(query,devices,trackers):
    pair=physical_pair(devices)
    if pair is None:raise ValueError("Unverified physical pair")
    rows=query("SELECT b.device_id,b.field_id,b.mapping_revision,b.signal_id,b.rule_json,b.start_address,b.word_count,b.serial_number AS source_serial,b.identity_words_json,b.identity_variants_json,b.function_code,f.field_key,f.unit,sg.signal_key FROM rakurs_decoder_bindings b JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number JOIN rakurs_modbus_fields f ON f.id=b.field_id LEFT JOIN rakurs_signals sg ON sg.id=b.signal_id WHERE b.enabled=1 AND b.function_code=3 AND b.device_id IN (1,2) AND f.field_key IN ('p3_0221','p3_0222')")
    selected={}
    for t in trackers:
        s,m=t["slot"],t["mppt"];key,addr,signal=FIELDS[m]
        eligible=[b for b in rows if b["device_id"]==s and b["field_key"]==key and b["start_address"]==addr and b["word_count"]==1 and b["signal_key"]==signal and b["unit"]=="W" and b["source_serial"]==pair[s]["serial_number"] and b["mapping_revision"]]
        if len(eligible)!=1:raise ValueError("Missing or ambiguous MPPT binding")
        selected[s,m]=eligible[0]
    identity=[METHOD,[(i,pair[i]["device_key"],pair[i]["serial_number"]) for i in (1,2)],
              [[t["slot"],t["mppt"],t["strings"],t["panels_per_string"],t["kwp"],selected[t["slot"],t["mppt"]]["mapping_revision"]] for t in trackers]]
    return selected,hashlib.sha256(json.dumps(identity,separators=(",",":")).encode()).hexdigest()

def iso(t):
    return t.replace(tzinfo=timezone.utc).isoformat().replace("+00:00","Z")

def stamp(t):
    return datetime.fromisoformat(t.replace("Z","+00:00")).astimezone(timezone.utc).replace(tzinfo=None)

def report(day,cutoff,trackers,streams,signature):
    lo=utc_midnight(day);end=utc_midnight(day+timedelta(days=1))
    hi=min(end,cutoff.replace(minute=0,second=0,microsecond=0))
    if hi<=lo:raise ValueError("No completed hour")
    hours=[]
    a=lo
    while a<hi:
        z=a+timedelta(hours=1)
        values=[]
        for t in trackers:
            r=integrate(streams.get((t["slot"],t["mppt"]),[]),a,z,nonnegative=True)
            values.append(None if r is None else str(r["positive"]))
        complete=all(v is not None for v in values)
        hours.append({"start_utc":iso(a),"end_utc":iso(z),"values_kwh":values,
                      "common_kwh":str(sum((D(v) for v in values),D(0))) if complete else None})
        a=z
    common=[h for h in hours if h["common_kwh"] is not None]
    summary=[]
    for i,t in enumerate(trackers):
        vals=[D(h["values_kwh"][i]) for h in hours if h["values_kwh"][i] is not None]
        common_vals=[D(h["values_kwh"][i]) for h in common]
        total=sum(vals,D(0)) if vals else None
        shared=sum(common_vals,D(0)) if common_vals else None
        summary.append({"slot":t["slot"],"mppt":t["mppt"],"kwp":t["kwp"],"covered_hours":len(vals),
                        "estimated_kwh":None if total is None else str(total),
                        "common_kwh":None if shared is None else str(shared),
                        "specific_common_kwh_kwp":None if shared is None else str(shared/D(str(t["kwp"])))})
    return {"schema":SCHEMA,"method":METHOD,"date":day.isoformat(),"source_signature":signature,
            "source_cutoff_utc":iso(cutoff),"window_start_utc":iso(lo),"window_end_utc":iso(hi),
            "calendar_hours":int((end-lo).total_seconds()/3600),"completed_hours":len(hours),
            "common_hours":len(common),"common_kwh":str(sum((D(h["common_kwh"]) for h in common),D(0))) if common else None,
            "physical_energy_verified":False,"max_gap_seconds":MAX_POWER_GAP,"trackers":summary,"hours":hours}

def bounded_stream_query(query,sql,args):
    """Split only a timed-out indexed stream read; preserve its raw row cap.

    SQL BETWEEN is inclusive. Disjoint microsecond ranges retain all rows,
    including duplicate timestamps and invalid evidence, without double reads.
    All retries use the original transaction and its fixed cutoff.
    """
    from pymysql.err import OperationalError
    if not sql.startswith("SELECT s.observed_at_utc AS t,CASE WHEN EXISTS ("):
        raise ValueError("Unexpected MPPT stream query")
    prefix=args[:-3]
    def read(lo,hi,limit):
        try:
            return query(sql,(*prefix,lo,hi,limit))
        except OperationalError as exc:
            if not exc.args or exc.args[0]!=3024 or hi-lo<=timedelta(hours=1):
                raise
        mid=lo+(hi-lo)//2
        first=read(lo,mid,limit)
        if len(first)>=limit:return first
        return first+read(mid+timedelta(microseconds=1),hi,limit-len(first))
    return read(*args[-3:])


def build(day,topology):
    from .app import app,conn,parallel_registered_devices
    trackers=active_trackers(topology)
    with app.app_context():
        db=conn()
        started=monotonic()
        try:
            with db.cursor() as c:c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            def query(sql,args=()):
                left=35-(monotonic()-started)
                if left<=0 or not sql.startswith("SELECT "):raise TimeoutError("MPPT read budget")
                with db.cursor() as c:
                    c.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(min(3500,max(1,int(left*1000))))+") */ "+sql[7:],args)
                    return list(c.fetchall())
            devices=parallel_registered_devices()
            selected,signature=bindings(query,devices,trackers)
            cutoff=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
            lo=utc_midnight(day);hi=min(utc_midnight(day+timedelta(days=1)),cutoff.replace(minute=0,second=0,microsecond=0))
            if hi<=lo:return None
            streams={key:query_common_points(lambda sql,args:bounded_stream_query(query,sql,args),b,lo,hi,cutoff,strict_span=True) for key,b in selected.items()}
            return report(day,cutoff,trackers,streams,signature)
        finally:db.rollback()

def validate(r):
    if r["schema"]!=SCHEMA or r["method"]!=METHOD or r["physical_energy_verified"] is not False or r["max_gap_seconds"]!=120:raise ValueError("Invalid report contract")
    day=date.fromisoformat(r["date"])
    lo,hi,cutoff=[stamp(r[k]) for k in ("window_start_utc","window_end_utc","source_cutoff_utc")]
    end=utc_midnight(day+timedelta(days=1))
    if lo!=utc_midnight(day) or not lo<hi<=min(end,cutoff) or hi!=cutoff.replace(minute=0,second=0,microsecond=0) and hi!=end:
        raise ValueError("Invalid report window")
    if not re.fullmatch("[0-9a-f]{64}",r["source_signature"]):raise ValueError("Invalid signature")
    def num(v):
        if not isinstance(v,str):raise ValueError("Invalid numeric encoding")
        x=D(v)
        if not x.is_finite() or x<0:raise ValueError("Invalid energy")
        return x
    ts=r["trackers"];keys=[(t["slot"],t["mppt"]) for t in ts]
    if not 1<=len(keys)<=4 or keys!=sorted(set(keys)) or any(s not in (1,2) or m not in (1,2) for s,m in keys):raise ValueError("Invalid tracker inventory")
    hs=r["hours"];n=int((hi-lo).total_seconds()/3600)
    if len(hs)!=n or n!=r["completed_hours"] or r["calendar_hours"]!=int((end-lo).total_seconds()/3600):raise ValueError("Invalid hour count")
    shared=[]
    for i,h in enumerate(hs):
        a=lo+timedelta(hours=i)
        if stamp(h["start_utc"])!=a or stamp(h["end_utc"])!=a+timedelta(hours=1) or len(h["values_kwh"])!=len(ts):raise ValueError("Invalid hour axis")
        vals=[None if v is None else num(v) for v in h["values_kwh"]]
        if all(v is not None for v in vals):
            if num(h["common_kwh"])!=sum(vals,D(0)):raise ValueError("Common hour mismatch")
            shared.append(h)
        elif h["common_kwh"] is not None:raise ValueError("False complete hour")
    def total(vals):
        return sum(vals,D(0)) if vals else None
    def optional(v):return None if v is None else num(v)
    if r["common_hours"]!=len(shared) or optional(r["common_kwh"])!=total([num(h["common_kwh"]) for h in shared]):raise ValueError("Common summary mismatch")
    for i,t in enumerate(ts):
        vals=[num(h["values_kwh"][i]) for h in hs if h["values_kwh"][i] is not None]
        cv=[num(h["values_kwh"][i]) for h in shared]
        kwp=D(str(t["kwp"]))
        if not kwp.is_finite() or kwp<=0 or t["covered_hours"]!=len(vals) or optional(t["estimated_kwh"])!=total(vals) or optional(t["common_kwh"])!=total(cv):raise ValueError("Tracker summary mismatch")
        if optional(t["specific_common_kwh_kwp"])!=(total(cv)/kwp if cv else None):raise ValueError("Specific yield mismatch")
    return day,cutoff,lo,hi,r["source_signature"],json.dumps(r,allow_nan=False,separators=(",",":"))

def store(db,r):
    row=validate(r);day,cutoff,lo,hi,sig,payload=row
    try:
        with db.cursor() as c:
            c.execute("START TRANSACTION")
            c.execute("SELECT UTC_TIMESTAMP(6) AS utc")
            if cutoff>c.fetchone()["utc"]:raise ValueError("Future source cutoff")
            c.execute("SELECT snapshot_utc,window_end_utc,source_signature,report_json FROM "+TABLE+" WHERE local_day=%s FOR UPDATE",(day,))
            old=c.fetchone()
            if old is None:
                c.execute("INSERT INTO "+TABLE+" (local_day,snapshot_utc,window_start_utc,window_end_utc,source_signature,report_json) VALUES (%s,%s,%s,%s,%s,%s)",row);state="inserted"
            elif old["snapshot_utc"]>cutoff or old["window_end_utc"]>hi:state="older_skipped"
            elif old["snapshot_utc"]==cutoff:
                if json.loads(old["report_json"])!=r:raise ValueError("Conflicting source snapshot")
                state="unchanged"
            else:
                # Do not replace a valid record with an all-missing result.
                if old["source_signature"]==sig and not any(t["covered_hours"] for t in r["trackers"]) and any(t["covered_hours"] for t in json.loads(old["report_json"])["trackers"]):raise ValueError("Refusing all-missing replacement")
                c.execute("UPDATE "+TABLE+" SET snapshot_utc=%s,window_start_utc=%s,window_end_utc=%s,source_signature=%s,report_json=%s WHERE local_day=%s",(cutoff,lo,hi,sig,payload,day));state="updated"
        db.commit()
    except BaseException:db.rollback();raise
    return {"date":day.isoformat(),"state":state,"common_hours":r["common_hours"],"common_kwh":r["common_kwh"]}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=("build","store","refresh"))
    p.add_argument("--date",type=date.fromisoformat)
    p.add_argument("--check",action="store_true")
    a=p.parse_args()
    today=datetime.now(ZONE).date()
    if a.action=="build":
        if os.environ.get("RAKURS_DB_USER")!=READER or os.environ.get("RAKURS_MYSQL_REQUIRE_TLS")!="1" or a.date is None or a.date>today:raise ValueError("Dedicated reader and nonfuture day required")
        # systemd LoadCredential securely copies the root-owned topology.
        with (Path(os.environ["CREDENTIALS_DIRECTORY"])/"pv-topology.json").open("rb") as f:raw=f.read(8193)
        if len(raw)>8192:raise ValueError("Topology size")
        out=build(a.date,validate_topology(json.loads(raw)))
    elif a.action=="store":
        if os.environ.get("RAKURS_DB_USER")!=WRITER or os.environ.get("RAKURS_MYSQL_REQUIRE_TLS")!="1":raise ValueError("Dedicated writer required")
        raw=sys.stdin.buffer.read(200001)
        if len(raw)>200000:raise ValueError("Bundle limit")
        from .app import open_db
        db=open_db()
        try:out=store(db,json.loads(raw))
        finally:db.close()
    else:
        if a.date is not None and a.date>today:raise ValueError("Future day")
        days=[a.date] if a.date else [today-timedelta(days=1),today]
        out=[]
        for day in days:
            r=invoke(READER,"standalone.mppt_rollup",["build","--date",day.isoformat()],timeout=45)
            if r is None:continue
            validate(r)
            if a.check:out.append({"date":r["date"],"common_hours":r["common_hours"],"common_kwh":r["common_kwh"],"trackers":r["trackers"]})
            else:out.append(invoke(WRITER,"standalone.mppt_rollup",["store"],payload=json.dumps(r,allow_nan=False).encode(),timeout=15))
    print(json.dumps(out,allow_nan=False),flush=True)

if __name__=="__main__":main()
