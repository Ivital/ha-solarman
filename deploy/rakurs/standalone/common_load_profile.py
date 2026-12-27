"""Common load profile, never a certified site meter or raw phase frame.

The profile uses the existing eight-stream provisional power model. A
complete UTC hour requires twelve complete five-minute means. Missing hours
are not zeros. Historical references use only compatible daily rollups.
"""
import os
import logging
from datetime import timedelta, timezone
from decimal import Decimal as D
from statistics import median, quantiles
from time import monotonic
from zoneinfo import ZoneInfo

METHOD="common_full_5min_means_complete_hour_v1"
ZONE=ZoneInfo("Europe/Kyiv")
STEP=timedelta(minutes=5)
HOUR=timedelta(hours=1)


def office_load_mean(b):
    """Office load of one bucket: the two-branch contract when present (B16), else the legacy
    eight-stream mean of an older materialized bucket."""
    office=b.get("office_load")
    if office is not None:
        return office.get("mean_kw") if office.get("state")=="full" else None
    return b["channels"]["load"]["mean_kw"] if b["state"]=="full" else None


def office_load_state(b):
    office=b.get("office_load")
    return office.get("state") if office is not None else b["state"]


def hourly_profile(history):
    groups={}
    for b in history["buckets"]:
        lo,hi=b["start"],b["end"]
        hour=lo.replace(minute=0,second=0,microsecond=0)
        v=office_load_mean(b)
        if (hi-lo==STEP and lo==hour+STEP*((lo-hour)//STEP) and v is not None):
            value=D(str(v))
            if not value.is_finite() or value<0:
                raise ValueError("Invalid common load mean")
            if lo in groups.setdefault(hour,{}):
                raise ValueError("Duplicate load interval")
            groups[hour][lo]=value
    result=[]
    for lo,items in sorted(groups.items()):
        if set(items)!={lo+STEP*i for i in range(12)}:
            continue
        values=list(items.values())
        result.append({"start":lo,"mean_kw":sum(values,D(0))/12,"peak_5min_kw":max(values)})
    return {"method":METHOD,"hours":result}


def validated_hours(profile,lo,hi):
    from .energy_period_rollup import utc_value,finite
    if not isinstance(profile,dict) or profile.get("method")!=METHOD:
        raise ValueError("Unknown load profile method")
    rows=profile["hours"]
    if not isinstance(rows,list) or len(rows)>25:
        raise ValueError("Invalid hourly profile")
    out=[]
    prev=None
    for row in rows:
        t=utc_value(row["start"])
        mean,peak=finite(row["mean_kw"]),finite(row["peak_5min_kw"])
        if (not lo<=t<t+HOUR<=hi or t!=t.replace(minute=0,second=0,microsecond=0)
                or not 0<=mean<=peak or (prev is not None and t<=prev)):
            raise ValueError("Invalid load profile hour")
        out.append({"start":t,"mean_kw":mean,"peak_5min_kw":peak})
        prev=t
    return out



def planning_profile(records,buckets,cutoff,days,minimum=3):
    """Median complete hours from compatible persisted daily power profiles.

    Match local hour and weekday/weekend class of each target. On a repeated
    DST hour average that day's two complete hours, so a day votes only once.
    Missing hours never become zero; no target-day or future observations.
    """
    from datetime import date
    from .energy_period_rollup import utc_midnight,utc_value
    source={}
    seen=set()
    for record in records:
        day=date.fromisoformat(record["date"])
        if day in seen or not cutoff-timedelta(days=days)<=day<cutoff:
            raise ValueError("Unexpected planning profile date")
        seen.add(day)
        report=record["report"]
        lo,hi=utc_midnight(day),utc_midnight(day+timedelta(days=1))
        if utc_value(report["last"])!=hi or "load_profile" not in report:
            continue
        for row in validated_hours(report["load_profile"],lo,hi):
            local=row["start"].replace(tzinfo=timezone.utc).astimezone(ZONE)
            source.setdefault((local.weekday()<5,local.hour),{}).setdefault(day,[]).append(row["mean_kw"])
    result=[]
    for lo,hi,*_ in buckets:
        local=lo.replace(tzinfo=timezone.utc).astimezone(ZONE)
        per_day=source.get((local.weekday()<5,local.hour),{})
        values=[sum(v,D(0))/len(v) for v in per_day.values()]
        result.append({"start":lo,"end":hi,"load_kwh":float(median(values)) if len(values)>=minimum else None,
                       "history_samples":len(values)})
    return result


def read_planning_profile(open_db,devices,buckets,cutoff,days,minimum=3):
    from .energy_integral_audit import select_bindings
    from .energy_period_rollup import source_signature
    from .energy_rollup_store import read_records
    if days not in (7,14,30):
        raise ValueError("Invalid history days")
    started=monotonic()
    db=open_db()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            remaining=2.5-(monotonic()-started)
            if remaining<=0 or not sql.startswith("SELECT "):
                raise TimeoutError("Planning rollup read budget")
            with db.cursor() as cur:
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(min(1500,max(1,int(remaining*1000))))+") */ "+sql[7:],args)
                return list(cur.fetchall())
        now=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
        selected=select_bindings(query,devices,common_only=True)
        provenance=[{"device_id":did,"channel":ch,"field_key":b["field_key"],
                     "mapping_revision":b["mapping_revision"]} for (did,ch),b in sorted(selected.items())]
        sig=source_signature(devices,provenance)
        records=read_records(query,cutoff-timedelta(days=days),cutoff,now,sig)
        return planning_profile(records,buckets,cutoff,days,minimum),sig
    finally:
        try:
            db.rollback()
        finally:
            db.close()


def references(day,history,records,now=None):
    from .energy_period_rollup import utc_midnight,utc_value
    days=[(day-timedelta(days=i)).isoformat() for i in range(6,-1,-1)]
    week={}
    # A local hour that occurs twice (autumn DST change) shares one display cell: the maximum of both.
    repeated=set()
    week_coverage={d:0 for d in days}
    baseline={}
    dates=set()
    for record in records:
        from datetime import date
        d=date.fromisoformat(record["date"])
        if not day-timedelta(days=28)<=d<day:
            continue
        report=record["report"]
        lo,hi=utc_midnight(d),utc_midnight(d+timedelta(days=1))
        if utc_value(report["last"])!=hi or "load_profile" not in report:
            continue
        hours=validated_hours(report["load_profile"],lo,hi)
        if hours:
            dates.add(d.isoformat())
        if d.isoformat() in week_coverage:
            week_coverage[d.isoformat()]=len(hours)
        for row in hours:
            local=row["start"].replace(tzinfo=timezone.utc).astimezone(ZONE)
            h=local.hour
            if d.isoformat() in days:
                key=(d.isoformat(),h)
                if key in week:
                    repeated.add(key)
                week[key]=max(week.get(key,D(0)),row["peak_5min_kw"])
            if (d.weekday()<5)==(day.weekday()<5):
                baseline.setdefault(h,{}).setdefault(d,[]).append(row["mean_kw"])
    selected_hours=hourly_profile(history)["hours"]
    week_coverage[day.isoformat()]=len(selected_hours)
    for row in selected_hours:
        local=row["start"].replace(tzinfo=timezone.utc).astimezone(ZONE)
        key=(day.isoformat(),local.hour)
        if key in week:
            repeated.add(key)
        week[key]=max(week.get(key,D(0)),row["peak_5min_kw"])
    band=[]
    t=utc_midnight(day)
    while t+HOUR<=utc_midnight(day+timedelta(days=1)):
        h=t.replace(tzinfo=timezone.utc).astimezone(ZONE).hour
        values=sorted(sum(v,D(0))/len(v) for v in baseline.get(h,{}).values())
        if len(values)>=3:
            q1,_,q3=quantiles(values,method="inclusive")
            band.append({"start":t,"end":t+HOUR,"low":q1,"high":q3,"reference_days":len(values)})
        t+=HOUR
    # Count real UTC hours (23/24/25 in Kyiv), not heatmap display cells.
    # A repeated local hour may share a display cell, but counts twice here.
    # The denominator contains only hours that have already ended: the current day is
    # not penalised for hours that have not happened yet, and a future day has none.
    from datetime import date,datetime
    if now is None:
        now=datetime.now(timezone.utc).replace(tzinfo=None)
    elif now.tzinfo is not None:
        now=now.astimezone(timezone.utc).replace(tzinfo=None)
    now_hour=now.replace(minute=0,second=0,microsecond=0)
    coverage=[]
    for key in days:
        d=date.fromisoformat(key)
        lo,hi=utc_midnight(d),utc_midnight(d+timedelta(days=1))
        expected=max(0,(min(hi,now_hour)-lo)//HOUR)
        coverage.append({"day":key,"complete_hours":week_coverage[key],"calendar_hours":expected})
    return {"days":days,"hours":[{"day":d,"hour":h,"peak":v,**({"repeated":True} if (d,h) in repeated else {})} for (d,h),v in sorted(week.items())],
            "band":band,"historical_profile_days":len(dates),"week_coverage":coverage,
            "selected_day_statistics":load_statistics(day,history,selected_hours)}


def load_statistics(day,history,hours):
    """Separate five-minute maxima from hourly means and night baseline.
    
    A complete zero is valid. Partial hours cannot contribute to hourly
    maxima or the night baseline. No claim of instantaneous peak capture.
    """
    from .energy_period_rollup import utc_midnight
    lo,hi=utc_midnight(day),utc_midnight(day+timedelta(days=1))
    values=[]
    for b in history["buckets"]:
        if office_load_state(b)!="full" or b["end"]-b["start"]!=STEP or not lo<=b["start"]<b["end"]<=hi:
            continue
        v=office_load_mean(b)
        if v is not None:
            v=D(str(v))
            if v.is_finite() and v>=0:
                values.append(v)
    night=lambda t: t.replace(tzinfo=timezone.utc).astimezone(ZONE).hour<6
    night_values=[r["mean_kw"] for r in hours if night(r["start"])]
    expected_night=sum(night(lo+i*HOUR) for i in range((hi-lo)//HOUR))
    return {"peak_5min_kw":max(values,default=None),
            "complete_5min":len(values),"calendar_5min":(hi-lo)//STEP,
            "peak_hour_mean_kw":max((r["mean_kw"] for r in hours),default=None),
            "complete_hours":len(hours),"calendar_hours":(hi-lo)//HOUR,
            "night_median_hour_mean_kw":median(night_values) if night_values else None,
            "night_complete_hours":len(night_values),"night_calendar_hours":expected_night,
            "night_window_local":"00:00–06:00","instantaneous_peak_verified":False}


def profile_history(open_db,devices,lo,hi,cache_file=None):
    """Reuse the exact UTC5 aligned cache, with its existing freshness gate.

    Only the original power signature identifies daily load rollups. The
    aligned signature additionally includes SOC and must never replace it.
    """
    from .common_power_history import load_history
    if cache_file:
        from .history_cache import cached_report,replay_events
        db=open_db()
        try:
            with db.cursor() as cur:
                cur.execute("SELECT UTC_TIMESTAMP(6) AS utc")
                now=cur.fetchone()["utc"]
        finally:
            db.close()
        def live(a,b):
            return load_history(open_db,devices,a,b,aligned=True)
        # B17: the same replay-aware reader as the aligned Overview history. Buckets touched by an
        # archive import or a retrospective decode after their materialization are re-read from
        # MySQL; a replay too large for one request falls back to the direct read below.
        report=cached_report(cache_file,live,lo,hi,now,
                             replay_probe=lambda a,b,t:replay_events(open_db,a,b,t))
        if report is not None:
            signature=report.get("power_source_signature")
            if (isinstance(signature,str) and len(signature)==64
                    and all(c in "0123456789abcdef" for c in signature)):
                return {**report,"source_signature":signature}
    return load_history(open_db,devices,lo,hi)


def load_profile(open_db,devices,day,*,grid_state=False):
    from .energy_period_rollup import utc_midnight
    from .energy_rollup_store import read_records
    lo,hi=utc_midnight(day),utc_midnight(day+timedelta(days=1))
    history_started=monotonic()
    history=profile_history(open_db,devices,lo,hi,os.environ.get("RAKURS_HISTORY_CACHE_FILE"))
    history_ms=round((monotonic()-history_started)*1000,2)
    if grid_state:
        import pymysql
        try:
            report=read_grid_state(open_db,devices,lo,hi,history)
            report.setdefault("archive_performance",{})["history_ms"]=history_ms
            return report
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError) as exc:
            errno=exc.args[0] if isinstance(exc,pymysql.MySQLError) and exc.args and isinstance(exc.args[0],int) else None
            reason="sql_timeout" if errno in (3024,1317) else "database_read_error" if isinstance(exc,pymysql.MySQLError) else "query_budget" if isinstance(exc,TimeoutError) else "evidence_contract"
            GRID_LOGGER.warning("Grid state unavailable: %s type=%s errno=%s",reason,type(exc).__name__,errno)
            return {"method":GRID_STATE_METHOD,"state":"unavailable","reason":reason}
    signature=history.get("source_signature")
    records=[]
    references_state="available"
    if signature:
        started=monotonic()
        db=open_db()
        try:
            with db.cursor() as cur:
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            def query(sql,args=()):
                remaining=2-(monotonic()-started)
                if remaining<=0 or not sql.startswith("SELECT "):
                    raise TimeoutError("Load profile reference budget")
                with db.cursor() as cur:
                    cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(min(1500,max(1,int(remaining*1000))))+") */ "+sql[7:],args)
                    return list(cur.fetchall())
            import pymysql
            try:
                records=read_records(query,day-timedelta(days=28),day,history["source_cutoff_utc"],signature)
            except (pymysql.MySQLError,TimeoutError,ValueError,KeyError,TypeError,ArithmeticError) as exc:
                # Historical corridor and week map are optional. The main profile is already read and valid.
                GRID_LOGGER.warning("Load profile references unavailable: type=%s",type(exc).__name__)
                references_state="unavailable"
        finally:
            try:
                db.rollback()
            finally:
                db.close()
    ref=references(day,history,records)
    return {"state":history["state"],"start":lo,"end":hi,"method":METHOD,
            "scope":"common_eight_stream_estimate","load_contract":"office_load_two_branch_v1","source_signature":signature,
            "aggregation_verified":False,"estimated":True,
            "covered_seconds":history.get("covered_seconds"),
            "coverage_pct":history.get("coverage_pct"),
            "history_origin":history.get("history_origin","direct_mysql"),
            "references_state":references_state,
            "materialized_buckets":history.get("materialized_buckets",0),
            "materialized_oldest_refresh_utc":history.get("materialized_oldest_refresh_utc"),
            "frames":[{"t":b["start"]+(b["end"]-b["start"])/2,
                       "interval_start":b["start"],"interval_end":b["end"],"state":office_load_state(b),
                       "v":[office_load_mean(b),None,None,None]}
                      for b in history["buckets"]],**ref}


# V166 #194: conservative voltage-state attribution, not a certified outage log.
GRID_STATE_METHOD="master_voltage_endpoint_full_utc5_v1"
GRID_STATES=("normal_window","all_low","partial_low","outside_window","unknown")
GRID_FIELDS={"p3_0162":"V","p3_0163":"V","p3_0164":"V","p3_0169":"Hz"}
GRID_GAP=timedelta(seconds=45)
# One validity range for live frames and archive classification (phase vectors use the same 70 Hz limit).
MAX_VALID_HZ=70
GRID_LOGGER=logging.getLogger("rakurs.standalone")


def voltage_state(values):
    if set(values)!=set(GRID_FIELDS):
        return "unknown"
    try:
        # MySQL DECIMAL readings are already exact. Preserve the original
        # string conversion for all other input types.
        a,b,c,hz=(values[k] for k in ("p3_0162","p3_0163","p3_0164","p3_0169"))
        if a is None or b is None or c is None or hz is None:
            return "unknown"
        a,b,c,hz=(x if type(x) is D else D(str(x)) for x in (a,b,c,hz))
        if not (a.is_finite() and b.is_finite() and c.is_finite() and hz.is_finite()
                and 0<=a<=400 and 0<=b<=400 and 0<=c<=400 and 0<=hz<=MAX_VALID_HZ):
            return "unknown"
    except (ArithmeticError,ValueError,TypeError):
        return "unknown"
    al,bl,cl=a<=30,b<=30,c<=30
    an,bn,cn=180<=a<=260,180<=b<=260,180<=c<=260
    if al and bl and cl:
        return "all_low"
    if (al or bl or cl) and (al or an) and (bl or bn) and (cl or cn):
        return "partial_low"
    if an and bn and cn and 45<=hz<=55:
        return "normal_window"
    return "outside_window"

def grid_state_report(records,history,lo,hi,as_of):
    """Attribute full UTC5 load intervals only; no allocation over transitions."""
    from bisect import bisect_right
    if not lo<hi<=lo+timedelta(hours=25):
        raise ValueError("Invalid grid state window")
    end=max(lo,min(hi,as_of))
    grouped={}
    invalid=set()
    lower,upper=lo-GRID_GAP,min(hi+GRID_GAP,as_of)
    for r in records:
        fid=r["frame_id"]
        stamp=r["at_utc"]
        # Invalid or missing frame evidence is an explicit barrier at its time.
        if fid is None:
            fid=("unverified",stamp)
        if not lower<=stamp<=upper:
            continue
        key=r["field_key"]
        frame=grouped.setdefault(fid,{"stamp":stamp,"values":{}})
        if (r["frame_id"] is None or frame["stamp"]!=stamp or key not in GRID_FIELDS or
                r["unit"]!=GRID_FIELDS[key] or key in frame["values"]):
            invalid.add(fid)
        frame["values"][key]=r["value_decimal"]
    # Repeated timestamps are ambiguous; they must interrupt coverage.
    by_time={}
    for fid,f in grouped.items():
        t=f["stamp"]
        state="unknown" if fid in invalid else voltage_state(f["values"])
        by_time[t]=state if t not in by_time else "unknown"
    points=sorted(by_time.items())
    stamps=[p[0] for p in points]
    totals={k:{"seconds":0,"load_seconds":0,"energy_kwh":None} for k in GRID_STATES}
    buckets={}
    for b in history.get("buckets",[]):
        a,z=b["start"],b["end"]
        if a in buckets:
            raise ValueError("Duplicate load bucket")
        if z-a==STEP and office_load_state(b)=="full":
            v=office_load_mean(b)
            if v is not None:
                v=D(str(v))
                if v.is_finite() and v>=0:
                    buckets[a]=(z,v)
    episodes=[]
    t=lo
    while t<end:
        z=min(t+STEP,end)
        state="unknown"
        if z-t==STEP and len(stamps)>=2:
            idx=bisect_right(stamps,t)-1
            cursor=t
            candidate=None
            while 0<=idx<len(points)-1 and cursor<z:
                a,sa=points[idx]
                b,sb=points[idx+1]
                if not a<=cursor<b or b-a>GRID_GAP or sa!=sb or sa=="unknown":
                    break
                if candidate is not None and sa!=candidate:
                    break
                candidate=sa
                cursor=min(b,z)
                idx+=1
            if cursor==z and candidate is not None:
                state=candidate
        duration=(z-t).total_seconds()
        entry=totals[state]
        entry["seconds"]+=duration
        # An unknown-state full load bucket is useful as unattributed energy,
        # never as energy during an outage.
        load=buckets.get(t)
        energy=None
        if load is not None and load[0]==z:
            energy=load[1]*D(str(duration))/3600
            entry["load_seconds"]+=duration
            entry["energy_kwh"]=(entry["energy_kwh"] or D(0))+energy
        if episodes and episodes[-1]["state"]==state and episodes[-1]["end"]==t:
            ep=episodes[-1]
            ep["end"]=z
        else:
            ep={"state":state,"start":t,"end":z,"load_seconds":0,"energy_kwh":None}
            episodes.append(ep)
        if energy is not None:
            ep["load_seconds"]+=duration
            ep["energy_kwh"]=(ep["energy_kwh"] or D(0))+energy
        t=z
    return {"method":GRID_STATE_METHOD,"state":"available" if any(totals[k]["seconds"] for k in GRID_STATES[:-1]) else "unavailable",
            "source_slot":1,"source_scope":"master_grid_voltage_report",
            "start":lo,"end":end,"elapsed_seconds":(end-lo).total_seconds(),
            "calendar_seconds":(hi-lo).total_seconds(),"states":totals,"episodes":episodes,
            "thresholds":{"low_max_v":30,"normal_min_v":180,"normal_max_v":260,"normal_min_hz":45,"normal_max_hz":55,"max_gap_s":45},
            "bucket_seconds":300,"estimated":True,"outage_verified":False,
            "aggregation_verified":False,"wire_crc_replayed":False}


GRID_ADDRESSES={"p3_0162":598,"p3_0163":599,"p3_0164":600,"p3_0169":609}
CT_FIELDS={"p3_%04d"%n:"W" for n in range(176,180)}
CT_ADDRESSES={"p3_%04d"%n:616+n-176 for n in range(176,180)}
# V86.5 commissioned signed32: low words 616–619, high words 705–708.
CT_WORD_OFFSETS=(0,89)
CT_METHOD="master_external_ct_signed_frames_v1"


def grid_evidence_rows(query,serial,lower,upper,*,fields=GRID_FIELDS,addresses=GRID_ADDRESSES,word_offsets=(0,),slot=1,primary_joins=False):
    """Bounded PK range reads; retain invalid records rather than join them away.

    For grid-state-only, prefer exact PK joins to evidence, frame, poll and
    fingerprint; the LEFT JOIN predicates and invalid-row barriers stay intact.
    """
    pk=" FORCE INDEX (PRIMARY)" if primary_joins else ""
    if type(slot) is not int or slot not in (1,2):
        raise ValueError("Unknown physical slot")
    suffix="_01" if slot==1 else "_02"
    marks=",".join(["%s"]*len(fields))
    bindings=query(
        "SELECT b.field_id,b.mapping_revision,b.signal_id,b.start_address,b.word_count,b.rule_json,"
        "b.identity_words_json,b.identity_variants_json,b.serial_number,b.function_code,k.field_key,k.unit "
        "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields k ON k.id=b.field_id "
        "WHERE b.device_id="+str(slot)+" AND b.enabled=1 AND b.function_code=3 AND b.serial_number=%s "
        "AND k.field_key IN ("+marks+")",
        (serial,*fields))
    if (len(bindings)!=len(fields) or {b["field_key"] for b in bindings}!=set(fields)
            or len({b["field_id"] for b in bindings})!=len(fields)):
        raise ValueError("Missing or ambiguous grid bindings")
    result=[]
    for b in sorted(bindings,key=lambda x:x["field_key"]):
        key=b["field_key"]
        from .verified_decode import binding_offsets,parse_json
        if (b["unit"]!=fields[key] or b["start_address"]!=addresses[key]
                or b["word_count"]!=len(word_offsets) or not b["mapping_revision"]):
            raise ValueError("Unexpected field binding layout")
        if word_offsets!= (0,):
            rule=parse_json(b["rule_json"])
            if (not isinstance(rule,dict) or tuple(binding_offsets(b))!=word_offsets
                    or rule.get("mode")!="numeric" or rule.get("signed") is not True
                    or rule.get("word_order")!=[1,0] or D(str(rule.get("scale")))!=1
                    or b["start_address"]+word_offsets[-1]>=584+125):
                raise ValueError("Unexpected signed32 CT binding rule")
        from .verified_decode import revision_filter
        revision_sql,revisions=revision_filter("e.mapping_revision",b)
        # Exact primary range on (device_id,field_id,observed_at_utc).
        # LEFT JOIN retains bad/missing evidence as NULL, with exact timestamps.
        data=query(
            "SELECT CASE WHEN fp.poll_id IS NOT NULL AND s.quality='good' "
            "AND s.ingest_source='rakurs_verified_decoder' AND s.value_decimal IS NOT NULL "
            "THEN f.id ELSE NULL END AS frame_id,s.observed_at_utc AS at_utc,s.value_decimal,p.poll_uid "
            "FROM rakurs_modbus_field_samples s FORCE INDEX (PRIMARY) "
            "LEFT JOIN rakurs_decoded_evidence e"+pk+" ON e.device_id=s.device_id AND e.field_id=s.field_id "
            "AND e.observed_at_utc=s.observed_at_utc AND "+revision_sql+" AND e.signal_id <=> %s "
            "LEFT JOIN rakurs_modbus_frames f"+pk+" ON f.id=e.frame_id AND f.poll_id=e.poll_id "
            "AND f.device_id=e.device_id AND f.captured_at_utc=e.observed_at_utc "
            "AND f.status='ok' AND f.function_code=3 AND f.start_address=584 AND f.requested_count=125 "
            "LEFT JOIN rakurs_modbus_poll_runs p"+pk+" ON p.id=f.poll_id AND p.device_id=f.device_id "
            "AND p.observed_at_utc BETWEEN %s AND %s "
            "AND LEFT(p.poll_uid,6)='v100p_' AND RIGHT(p.poll_uid,3)='"+suffix+"' "
            "AND p.status='complete' AND p.quality='good' AND p.ingest_source='rakurs_full_scan' "
            "AND p.slave_id="+str(slot)+" AND p.transport IN ('gateway','modbus-tcp') AND p.response_count>0 "
            "AND p.request_count=p.response_count AND p.exception_count=0 "
            "LEFT JOIN rakurs_modbus_poll_fingerprints fp"+pk+" ON fp.poll_id=p.id "
            "WHERE s.device_id="+str(slot)+" AND s.field_id=%s AND s.observed_at_utc BETWEEN %s AND %s "
            "ORDER BY s.observed_at_utc LIMIT 15001",
            (*revisions,b["signal_id"],lower,upper,b["field_id"],lower,upper))
        if len(data)>15000:
            raise ValueError("Grid stream row bound")
        result.extend({**r,"field_key":key,"unit":b["unit"]} for r in data)
    return result


def read_grid_state(open_db,devices,lo,hi,history):
    from .paired_snapshot import physical_pair
    pair=physical_pair(devices)
    if pair is None:
        raise ValueError("Unverified commissioned pair")
    db=open_db()
    began=monotonic()
    calls=0
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            cur.execute("SELECT UTC_TIMESTAMP(6) AS utc")
            now=cur.fetchone()["utc"]
            calls+=1
            if min(hi,now)<=lo:
                return grid_state_report([],history,lo,hi,now)
            lower=lo-GRID_GAP
            upper=min(hi+GRID_GAP,now)
            def query(sql,args):
                nonlocal calls
                remaining=4.5-(monotonic()-began)
                if remaining<=0:
                    raise TimeoutError("Grid state archive budget")
                if not sql.startswith("SELECT "):
                    raise ValueError("Expected SELECT")
                ms=max(1,int(remaining*1000))
                calls+=1
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(ms)+") */ "+sql[7:],args)
                return list(cur.fetchall())
            evidence_started=monotonic()
            data=grid_evidence_rows(query,pair[1]["serial_number"],lower,upper,primary_joins=True)
            evidence_ms=round((monotonic()-evidence_started)*1000,2)
        classify_started=monotonic()
        report=grid_state_report(data,history,lo,hi,now)
        classification_ms=round((monotonic()-classify_started)*1000,2)
        report["archive_performance"]={"select_calls":calls,"rows":len(data),
            "evidence_ms":evidence_ms,"classification_ms":classification_ms,
            "unverified_rows":sum(r["frame_id"] is None for r in data),
            "elapsed_ms":round((monotonic()-began)*1000,2),
            "strategy":"indexed_four_field_primary_joins_v2"}
        return report
    finally:
        try:
            db.rollback()
        finally:
            db.close()


def ct_signed_report(records,lo,hi,as_of):
    """Native signed W only; no inferred import/export or compliance."""
    if not lo<hi<=lo+timedelta(hours=7):
        raise ValueError("Expected bounded local six-hour window")
    end=max(lo,min(hi,as_of))
    by_time={t:v for t,v,uid in exact_phase_points(records,CT_FIELDS,lo,end)}
    points=sorted(by_time.items())
    names=("L1","L2","L3","total")
    def sign(x):
        return "positive" if x>0 else "negative" if x<0 else "zero"
    result={name:{"counts":dict.fromkeys(("positive","negative","zero"),0),
                  "min_w":None,"max_w":None,
                  "endpoint_seconds":dict.fromkeys(("positive","negative","zero","transition"),0)}
            for name in names}
    accepted=0
    mixed=0
    for _,v in points:
        if v is None:
            continue
        accepted+=1
        mixed+=int(any(x<0 for x in v[:3]) and any(x>0 for x in v[:3]))
        for name,x in zip(names,v):
            r=result[name]
            r["counts"][sign(x)]+=1
            r["min_w"]=x if r["min_w"] is None else min(x,r["min_w"])
            r["max_w"]=x if r["max_w"] is None else max(x,r["max_w"])
    covered=D(0)
    from .energy_integral_audit import seconds
    for (a,v),(b,w) in zip(points,points[1:]):
        if v is None or w is None or not timedelta(0)<b-a<=GRID_GAP:
            continue
        dt=seconds(b-a)
        covered+=dt
        for name,x,y in zip(names,v,w):
            s=sign(x) if sign(x)==sign(y) else "transition"
            r=result[name]["endpoint_seconds"]
            r[s]+=dt
    return {"method":CT_METHOD,"state":"available" if accepted else "unavailable",
            "source_slot":1,"source_scope":"master_external_ct_only","unit":"W",
            "start":lo,"end":end,"elapsed_seconds":seconds(end-lo),
            "supported_seconds":covered,"unsupported_seconds":seconds(end-lo)-covered,
            "accepted_frames":accepted,"rejected_timestamps":len(points)-accepted,
            "mixed_phase_frames":mixed,"max_gap_seconds":45,"phases":result,
            "physical_direction_verified":False,"continuous_compliance_established":False,
            "wire_crc_replayed":False,"includes_all_voltage_states":True}


def paired_ct_signed_report(slot1_records,slot2_records,lo,hi,as_of):
    """Pair complete reports by batch while preserving invalid-sample barriers."""
    from collections import defaultdict
    if not lo<hi<=lo+timedelta(hours=7):
        raise ValueError("Expected bounded local six-hour window")
    end=max(lo,min(hi,as_of))
    max_skew=timedelta(seconds=2)
    batches=defaultdict(lambda: {1:[],2:[]})
    timeline={}
    def mark(t,value):
        # Simultaneous conflicting observations are always an unknown barrier.
        if t in timeline:
            timeline[t]=None
        else:
            timeline[t]=value
    for slot,records in ((1,slot1_records),(2,slot2_records)):
        for t,v,uid in exact_phase_points(records,CT_FIELDS,lo,end,slot=slot):
            if v is None or uid is None:
                mark(t,None)
            else:
                batches[uid][slot].append((t,v))
    for members in batches.values():
        first,second=members[1],members[2]
        if len(first)==len(second)==1 and abs(first[0][0]-second[0][0])<=max_skew:
            t1,v1=first[0]
            t2,v2=second[0]
            p3=tuple(a+b for a,b in zip(v1[:3],v2[:3]))
            # A pair is available only at its later observation time.
            mark(max(t1,t2),(*p3,sum(p3,D(0))))
        else:
            for t,_ in first+second:
                mark(t,None)
    points=sorted(timeline.items())
    names=("L1","L2","L3","total")
    def sign(x):
        return "positive" if x>0 else "negative" if x<0 else "zero"
    result={name:{"counts":dict.fromkeys(("positive","negative","zero"),0),
                  "min_w":None,"max_w":None,
                  "endpoint_seconds":dict.fromkeys(("positive","negative","zero","transition"),0)}
            for name in names}
    accepted=0
    mixed=0
    for _,v in points:
        if v is None:
            continue
        accepted+=1
        mixed+=int(any(x<0 for x in v[:3]) and any(x>0 for x in v[:3]))
        for name,x in zip(names,v):
            r=result[name]
            r["counts"][sign(x)]+=1
            r["min_w"]=x if r["min_w"] is None else min(x,r["min_w"])
            r["max_w"]=x if r["max_w"] is None else max(x,r["max_w"])
    covered=D(0)
    from .energy_integral_audit import seconds
    for (a,v),(b,w) in zip(points,points[1:]):
        if v is None or w is None or not timedelta(0)<b-a<=GRID_GAP:
            continue
        dt=seconds(b-a)
        covered+=dt
        for name,x,y in zip(names,v,w):
            s=sign(x) if sign(x)==sign(y) else "transition"
            r=result[name]["endpoint_seconds"]
            r[s]+=dt
    return {"method":CT_METHOD,"state":"available" if accepted else "unavailable",
            "source_slot":1,"paired_slots":[1,2],"source_scope":"paired_external_ct",
            "unit":"W","start":lo,"end":end,"elapsed_seconds":seconds(end-lo),
            "supported_seconds":covered,"unsupported_seconds":seconds(end-lo)-covered,
            "accepted_frames":accepted,"rejected_timestamps":len(points)-accepted,
            "mixed_phase_frames":mixed,"max_gap_seconds":45,"phases":result,
            "pair_max_skew_seconds":2,"pair_time":"later_observation",
            "physical_direction_verified":False,"continuous_compliance_established":False,
            "wire_crc_replayed":False,"includes_all_voltage_states":True}


def read_ct_signed(open_db,devices,lo,hi):
    from .paired_snapshot import physical_pair
    pair=physical_pair(devices)
    if pair is None:
        raise ValueError("Unverified commissioned pair")
    if not lo<hi<=lo+timedelta(hours=7):
        raise ValueError("Expected bounded CT window")
    db=open_db()
    began=monotonic()
    calls=0
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            cur.execute("SELECT UTC_TIMESTAMP(6) AS utc")
            now=cur.fetchone()["utc"]
            calls+=1
            upper=min(hi,now)
            if upper<=lo:
                return ct_signed_report([],lo,hi,now)
            def query(sql,args):
                nonlocal calls
                remaining=4.5-(monotonic()-began)
                if remaining<=0:
                    raise TimeoutError("CT archive budget")
                if not sql.startswith("SELECT "):
                    raise ValueError("Expected SELECT")
                calls+=1
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(max(1,int(remaining*1000)))+") */ "+sql[7:],args)
                return list(cur.fetchall())
            data1=grid_evidence_rows(query,pair[1]["serial_number"],lo,upper,fields=CT_FIELDS,addresses=CT_ADDRESSES,word_offsets=CT_WORD_OFFSETS,slot=1)
            data2=grid_evidence_rows(query,pair[2]["serial_number"],lo,upper,fields=CT_FIELDS,addresses=CT_ADDRESSES,word_offsets=CT_WORD_OFFSETS,slot=2)
            data=data1+data2
        report=paired_ct_signed_report(data1,data2,lo,hi,now)
        report["archive_performance"]={"select_calls":calls,"rows":len(data),
            "unverified_rows":sum(r["frame_id"] is None for r in data),
            "elapsed_ms":round((monotonic()-began)*1000,2)}
        return report
    finally:
        try:
            db.rollback()
        finally:
            db.close()


def zero_export_setting(records,slot):
    """A setpoint is neither a verified operating mode nor historical compliance."""
    result={"slot":slot,"register":104,"value_w":None,"state":"unavailable",
            "observed_at_utc":None,"age_seconds":None,"mode_verified":False}
    if len(records)!=1:
        return result
    r=records[0]
    import json
    regs=r.get("registers_json")
    try:
        if isinstance(regs,str):
            regs=json.loads(regs)
        v=D(str(r.get("value_decimal")))
        age=r.get("age_seconds")
        if (r.get("field_key")!="p3_0023" or regs!=[104] or r.get("unit")!="W"
                or not r.get("physical_verified") or not r.get("binding_active")
                or not v.is_finite() or v<0 or age is None or age<0
                or r.get("observed_at_utc") is None):
            return result
    except (ArithmeticError,TypeError,ValueError):
        return result
    result.update(value_w=v,state="fresh" if age<=120 else "archived",
                  observed_at_utc=r["observed_at_utc"],age_seconds=age)
    return result


LOAD_COMPARISON_METHOD="wire_verified_load_groups_interval_v1"
LOAD_GROUP_NAMES=("output","ups","load_consumption")


def load_comparison_report(paired,lo,hi):
    """Inspect one real wide capture inside a profile interval, never its mean."""
    from .site_measurement import GROUPS,phase_report,same_frame,reading
    base={"method":LOAD_COMPARISON_METHOD,"state":"unavailable","start":lo,"end":hi,
          "devices":[],"physical_boundary_verified":False,"aggregation_verified":False,
          "interval_mean":False,"alternative_encoding_verified":False}
    if (paired.get("state")!="available" or paired.get("wire_verified") is not True
            or paired.get("capture_layout")!="wide_v100"):
        return {**base,"reason":paired.get("state") if paired.get("state")!="available" else "wide_frame_required"}
    first,last=paired.get("first_at"),paired.get("at")
    if first is None or last is None or not lo<=first<=last<hi or not paired.get("batch_id"):
        return {**base,"reason":"outside_selected_interval"}
    devices=paired.get("devices",[])
    if [d.get("device_id") for d in devices]!=[1,2]:
        return {**base,"reason":"pair_missing"}
    result=[]
    for d in devices:
        slot=d["device_id"]
        raw={}
        duplicate=set()
        for r in paired.get("raw_diagnostics",[]):
            if r.get("device_id")!=slot:
                continue
            k=r.get("address")
            if k in raw:duplicate.add(k)
            raw[k]=r
        groups={}
        proofs={}
        for name in LOAD_GROUP_NAMES:
            keys,total,low,high=GROUPS[name]
            report=phase_report(d["fields"],name)
            records=[*report["phases"],report["total"]]
            item={"state":"unavailable","reason":"incomplete_group","words":[],
                  "primary_addresses":list(low),"high_word_addresses":list(high)}
            groups[name]=item
            if not report["same_frame"] or not lo<=records[0]["observed_at_utc"]<hi:
                continue
            words=[]
            for r,a,b in zip(records,low,high):
                x,y=raw.get(a),raw.get(b)
                if a in duplicate or b in duplicate or not same_frame([r,x,y]):
                    break
                lv,hv=x.get("uint16"),y.get("uint16")
                if any(type(v) is not int or not 0<=v<=65535 for v in (lv,hv)):
                    break
                value=(hv<<16)|lv
                if value>=2**31:value-=2**32
                if D(value)!=r["value"]:
                    break
                words.append({"low_address":a,"high_address":b,"low_uint16":lv,
                              "high_uint16":hv,"signed32_w":value})
            if len(words)!=4:
                item["reason"]="raw_signed32_mismatch_or_missing"
                continue
            values=[r["value"] for r in records]
            residual=sum(values[:3],D(0))-values[3]
            item.update(state="available",reason=None,words=words,
                        at=records[0]["observed_at_utc"],frame_id=records[0]["frame_id"],
                        values_w=values,residual_w=residual,sum_matches=residual==0)
            proofs[name]=records
        differences={}
        for a,b in (("output","ups"),("load_consumption","ups"),("load_consumption","output")):
            left,right=proofs.get(a),proofs.get(b)
            if left and right and same_frame(left+right):
                differences[a+"_minus_"+b]=[x["value"]-y["value"] for x,y in zip(left,right)]
            else:
                differences[a+"_minus_"+b]=None
        ac={}
        for name,first,unit in (("output_current",188,"A"),("output_voltage",185,"V"),
                                ("ups_voltage",201,"V"),("internal_ct_current",170,"A"),
                                ("external_ct_current",173,"A")):
            values=[reading(d["fields"],"p3_%04d"%(first+i),unit) for i in range(3)]
            # Each group must belong to the same verified local wide frame
            # as Load Consumption. No P/U inference, no sum across CTs.
            load=proofs.get("load_consumption")
            valid=bool(load) and same_frame(values+load)
            ac[name]={"state":"available" if valid else "unavailable","unit":unit,
                      "values": [r["value"] for r in values] if valid else None,
                      "at":values[0]["observed_at_utc"] if valid else None,
                      "frame_id":values[0]["frame_id"] if valid else None,
                      "source_fields":["p3_%04d"%(first+i) for i in range(3)],
                      "physical_boundary_verified":False}
        if slot==2:
            ac["external_ct_current"]["source_scope"]="secondary_report_diagnostic_only"
        result.append({"slot":slot,"groups":groups,"differences_w":differences,
                       "ac_reports":ac,"office_phase_current_verified":False})
    return {**base,"state":"available" if any(g["state"]=="available" for d in result for g in d["groups"].values()) else "unavailable",
            "batch_id":paired["batch_id"],"wire_verified":True,"first_at":first,"at":last,"devices":result}


def read_load_interval_comparison(query,devices,lo,hi):
    """Discover only terminal wide frames in the exact selected UTC5 interval."""
    from .paired_snapshot import physical_pair,load_paired_snapshot
    if hi-lo!=STEP or physical_pair(devices) is None:
        return load_comparison_report({"state":"unverified_pair_or_interval"},lo,hi)
    # Poll discovery remains bounded by the indexed device/time range;
    # the actual terminal frame timestamp, not insertion order, sets the cutoff.
    candidates=query(
        "SELECT p.poll_uid,f.captured_at_utc AS at_utc "
        "FROM rakurs_modbus_poll_runs p FORCE INDEX (ix_modbus_poll_device_time) "
        "JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id "
        "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
        "WHERE p.device_id=2 AND p.observed_at_utc BETWEEN %s AND %s "
        "AND LEFT(p.poll_uid,6)='v100p_' AND RIGHT(p.poll_uid,3)='_04' "
        "AND p.slave_id=2 AND p.status='complete' AND p.quality='good' "
        "AND p.ingest_source='rakurs_full_scan' AND p.request_count=p.response_count "
        "AND p.response_count>0 AND p.exception_count=0 "
        "AND f.status='ok' AND f.function_code=3 AND f.start_address=210 AND f.requested_count=8 "
        "AND f.captured_at_utc >= %s AND f.captured_at_utc < %s "
        "ORDER BY f.captured_at_utc DESC,p.id DESC LIMIT 4",
        (lo-timedelta(seconds=5),hi+timedelta(seconds=5),lo,hi))
    partial=None
    reason="no_completed_batch_in_interval"
    seen=set()
    attempts=0
    for candidate in candidates:
        uid,at=candidate["poll_uid"],candidate["at_utc"]
        if not lo<=at<hi or uid in seen:
            continue
        seen.add(uid)
        attempts+=1
        # Reference the terminal frame itself. This is historical validation,
        # not a live freshness relaxation or selection from a different interval.
        paired=load_paired_snapshot(query,devices,at,site_fields=True,batch_uid=uid)
        if paired.get("state")=="available" and paired.get("at")!=at:
            reason="terminal_timestamp_mismatch"
            continue
        result=load_comparison_report(paired,lo,hi)
        result["selection_attempts"]=attempts
        result["selection_method"]="completed_wide_terminal_v1"
        if result["state"]=="available":
            if all(g["state"]=="available" for d in result["devices"] for g in d["groups"].values()):
                return result
            if partial is None:
                partial=result
        else:
            reason=result.get("reason","invalid_batch")
    if partial is not None:
        return {**partial,"selection_attempts":attempts}
    return {**load_comparison_report({"state":reason},lo,hi),
            "selection_attempts":attempts,"selection_method":"completed_wide_terminal_v1"}


# V168–V171: one evidence rule for each complete phase frame, then an
# explicitly provisional paired branch-sum profile on the common UTC5 axis.
LOAD_PHASE_METHOD="paired_load_phase_utc5_v1"
LOAD_PHASE_FIELDS={"p3_%04d"%n:"W" for n in range(208,212)}
LOAD_PHASE_ADDRESSES={"p3_%04d"%n:650+n-208 for n in range(208,212)}
LOAD_PHASE_MAX_WINDOW=timedelta(hours=1)


def exact_phase_points(records,fields,lo,hi,*,include_end=False,slot=None,diagnostics=None):
    """Every observed timestamp is a barrier unless all four values agree.
    Reused frame IDs invalidate ALL of their timestamps, not just the first.
    """
    from collections import defaultdict
    import re
    by_time=defaultdict(list)
    frame_times=defaultdict(set)
    for r in records:
        t=r["at_utc"]
        if not (lo<=t<hi or include_end and t==hi):
            continue
        by_time[t].append(r)
        if r["frame_id"] is not None:
            frame_times[r["frame_id"]].add(t)
    points=[]
    for t,rows in sorted(by_time.items()):
        v=uid=None
        fids={r["frame_id"] for r in rows}
        if (len(rows)==len(fields) and len(fids)==1 and None not in fids
                and len(frame_times[next(iter(fids))])==1
                and {r["field_key"] for r in rows}==set(fields)
                and all(r["unit"]==fields[r["field_key"]] for r in rows)):
            try:
                values={r["field_key"]:D(str(r["value_decimal"])) for r in rows}
                vals=tuple(values[k] for k in fields)
                if all(x.is_finite() for x in vals) and sum(vals[:3],D(0))==vals[3]:
                    v=vals
                    if slot is not None:
                        uids={r.get("poll_uid") for r in rows}
                        if len(uids)==1:
                            candidate=next(iter(uids))
                            if isinstance(candidate,str) and re.fullmatch(r"v100p_[0-9a-f]{32}_0"+str(slot),candidate):
                                uid=candidate.rsplit("_",1)[0]
                        if uid is None:
                            v=None
            except (ArithmeticError,TypeError,ValueError):
                pass
        # Retain batch identity for a known rejected timestamp: never bridge
        # it with a later valid pair. Unknown batch IDs also remain barriers.
        if slot is not None and uid is None:
            candidates={r.get("poll_uid") for r in rows}
            candidates={u.rsplit("_",1)[0] for u in candidates if isinstance(u,str)
                        and re.fullmatch(r"v100p_[0-9a-f]{32}_0"+str(slot),u)}
            if len(candidates)==1:
                uid=next(iter(candidates))
        if diagnostics is not None and v is None:
            if None in fids:
                reason="missing_or_unverified_frame"
            elif len(fids)!=1:
                reason="mixed_frame_ids"
            elif len(frame_times[next(iter(fids))])!=1:
                reason="reused_frame_id"
            elif len(rows)!=len(fields) or {r["field_key"] for r in rows}!=set(fields):
                reason="missing_or_duplicate_field"
            elif any(r["unit"]!=fields[r["field_key"]] for r in rows):
                reason="unit_mismatch"
            else:
                reason="invalid_value_phase_sum_or_batch_identity"
            diagnostics[reason]=diagnostics.get(reason,0)+1
        points.append((t,v,uid))
    return points


def paired_phase_points(records,lo,hi,*,diagnostics=None):
    from collections import defaultdict
    batches=defaultdict(list)
    barriers=[]
    local={str(slot):{} for slot in (1,2)}
    reasons={}
    def count(reason):
        reasons[reason]=reasons.get(reason,0)+1
    for slot in (1,2):
        for at,values,uid in exact_phase_points(records[slot],LOAD_PHASE_FIELDS,lo,hi,
                                                include_end=True,slot=slot,diagnostics=local[str(slot)]):
            if uid is None:
                count("unknown_batch_timestamp")
                barriers.append((at,None,None))
            else:
                batches[uid].append((slot,at,values))
    for uid,items in batches.items():
        items.sort(key=lambda r:r[0])
        at=max(r[1] for r in items)
        if ([r[0] for r in items]==[1,2] and all(r[2] is not None for r in items)
                and timedelta(0)<=items[1][1]-items[0][1]<=timedelta(seconds=2)):
            barriers.append((at,tuple(r[2] for r in items),tuple(r[1] for r in items)))
        else:
            # All observed timestamps of a failed pair are explicit barriers.
            if [r[0] for r in items]!=[1,2]:
                count("missing_or_duplicate_slot")
            elif any(r[2] is None for r in items):
                count("invalid_local_frame")
            else:
                count("pair_skew_or_order")
            barriers.extend((t,None,None) for _,t,_ in items)
    by_time={}
    for t,v,stamps in barriers:
        if t in by_time:
            count("logical_timestamp_collision")
            by_time[t]=(None,None)
        else:
            by_time[t]=(v,stamps)
    if diagnostics is not None:
        diagnostics.update(local_rejected_timestamps=local,pair_rejection_events=reasons)
    return [(t,*v) for t,v in sorted(by_time.items())]


def phase_history_report(records,lo,hi,as_of):
    """5-minute trapezoidal means, same batch, max 2s skew/45s gap.
    Publish only full common time support, preserve native signed reports.
    No claim of physical site boundary or raw CRC replay.
    """
    from .energy_integral_audit import seconds
    if not lo<hi<=lo+LOAD_PHASE_MAX_WINDOW or lo.minute%5 or lo.second or lo.microsecond or hi.minute%5 or hi.second or hi.microsecond:
        raise ValueError("Expected bounded UTC5 phase history")
    end=min(hi,as_of)
    diagnostics={"local_rejected_timestamps":{"1":{},"2":{}},"pair_rejection_events":{}}
    points=paired_phase_points(records,lo-GRID_GAP,min(hi+GRID_GAP,as_of),diagnostics=diagnostics) if end>lo else []
    diagnostics["adjacent_valid_gaps_over_limit"]=sum(
        v is not None and w is not None and b-a>GRID_GAP
        for (a,v,_),(b,w,_) in zip(points,points[1:]))
    buckets=[]
    total_covered=D(0)
    left=lo
    while left+STEP<=end:
        right=left+STEP
        areas=[[D(0)]*4 for _ in (1,2)]
        coverage=D(0)
        support=0
        first=last=None
        for (a,v,ta),(b,w,tb) in zip(points,points[1:]):
            x,y=max(left,a),min(right,b)
            if x>=y or v is None or w is None or not timedelta(0)<b-a<=GRID_GAP:
                continue
            dt=seconds(b-a)
            dx,dy=seconds(x-a)/dt,seconds(y-a)/dt
            span=seconds(y-x)
            for j in range(2):
                for n in range(4):
                    start=v[j][n]+(w[j][n]-v[j][n])*dx
                    stop=v[j][n]+(w[j][n]-v[j][n])*dy
                    areas[j][n]+=(start+stop)*span/2
            coverage+=span
            support+=1
            # JSON arrays must be lists: the web serializer recursively
            # handles lists, not tuples containing datetime instances.
            if first is None:first={"logical_at":a,"slot_times":list(ta)}
            last={"logical_at":b,"slot_times":list(tb)}
        total_covered+=coverage
        full=coverage==300
        # Quantize phase means once; publish their exact arithmetic total.
        # Independently integrated total is checked before rounding.
        slot_means=[]
        for area in areas:
            if not full:
                slot_means.append(None)
                continue
            if abs(sum(area[:3],D(0))-area[3])>D("0.000001"):
                raise ValueError("Integrated phase residual")
            vals=[(v/300).quantize(D("0.000001")) for v in area[:3]]
            slot_means.append([*vals,sum(vals,D(0))])
        combined=[a+b for a,b in zip(*slot_means)] if full else None
        imbalance=None
        if full:
            mags=[abs(v) for v in combined[:3]]
            mean=sum(mags,D(0))/3
            if mean:
                imbalance=max(abs(v-mean) for v in mags)*100/mean
        buckets.append({"start":left,"end":right,"state":"full" if full else "partial" if coverage else "missing",
                        "covered_seconds":coverage,"pair_segments":support,"first_support":first,"last_support":last,
                        "slot_means_w":slot_means,"branch_sum_mean_w":combined,
                        "phase_magnitude_deviation_pct":imbalance})
        left=right
    return {"method":LOAD_PHASE_METHOD,"state":"available" if any(b["state"]=="full" for b in buckets) else "unavailable",
            "start":lo,"end":hi,"as_of":as_of,"unit":"W","estimated":True,
            "aggregation_verified":False,"physical_boundary_verified":False,"wire_crc_replayed":False,
            "source_fields":list(LOAD_PHASE_FIELDS),"source_scope":"load_consumption_branch_sum_hypothesis",
            "max_pair_skew_seconds":2,"max_gap_seconds":45,"buckets":buckets,
            "complete_buckets":sum(b["state"]=="full" for b in buckets),
            "expected_completed_buckets":len(buckets),"covered_seconds":total_covered,
            "valid_pairs":sum(v is not None for _,v,_ in points),"rejected_times":sum(v is None for _,v,_ in points),
            "diagnostics":diagnostics}


def read_phase_history(open_db,devices,lo,hi):
    from .paired_snapshot import physical_pair
    pair=physical_pair(devices)
    if pair is None or not lo<hi<=lo+LOAD_PHASE_MAX_WINDOW:
        raise ValueError("Expected verified pair and bounded phase interval")
    started=monotonic()
    calls=0
    db=open_db()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            def query(sql,args=()):
                nonlocal calls
                remaining=5-(monotonic()-started)
                if remaining<=0 or not sql.startswith("SELECT "):
                    raise TimeoutError("Phase history budget")
                calls+=1
                cur.execute("SELECT /*+ MAX_EXECUTION_TIME("+str(min(1500,max(1,int(remaining*1000))))+") */ "+sql[7:],args)
                return list(cur.fetchall())
            now=query("SELECT UTC_TIMESTAMP(6) AS utc")[0]["utc"]
            records={1:[],2:[]}
            if lo<min(hi,now):
                for slot in (1,2):
                    records[slot]=grid_evidence_rows(query,pair[slot]["serial_number"],lo-GRID_GAP,
                        min(hi+GRID_GAP,now),fields=LOAD_PHASE_FIELDS,addresses=LOAD_PHASE_ADDRESSES,
                        word_offsets=(0,6),slot=slot)
        report=phase_history_report(records,lo,hi,now)
        report["archive_performance"]={"select_calls":calls,"rows":sum(map(len,records.values())),
            "elapsed_ms":round((monotonic()-started)*1000,2)}
        return report
    finally:
        try:db.rollback()
        finally:db.close()

