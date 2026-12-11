"""Common load profile, never a certified site meter or raw phase frame.

The profile uses the existing eight-stream provisional power model. A
complete UTC hour requires twelve complete five-minute means. Missing hours
are not zeros. Historical references use only compatible daily rollups.
"""
import os
from datetime import timedelta, timezone
from decimal import Decimal as D
from statistics import median, quantiles
from time import monotonic
from zoneinfo import ZoneInfo

METHOD="common_full_5min_means_complete_hour_v1"
ZONE=ZoneInfo("Europe/Kyiv")
STEP=timedelta(minutes=5)
HOUR=timedelta(hours=1)


def hourly_profile(history):
    groups={}
    for b in history["buckets"]:
        lo,hi=b["start"],b["end"]
        hour=lo.replace(minute=0,second=0,microsecond=0)
        v=b["channels"]["load"]["mean_kw"]
        if (b["state"]=="full" and hi-lo==STEP and
                lo==hour+STEP*((lo-hour)//STEP) and v is not None):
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


def references(day,history,records):
    from .energy_period_rollup import utc_midnight,utc_value
    days=[(day-timedelta(days=i)).isoformat() for i in range(6,-1,-1)]
    week={}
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
                week[key]=max(week.get(key,D(0)),row["peak_5min_kw"])
            if (d.weekday()<5)==(day.weekday()<5):
                baseline.setdefault(h,{}).setdefault(d,[]).append(row["mean_kw"])
    selected_hours=hourly_profile(history)["hours"]
    week_coverage[day.isoformat()]=len(selected_hours)
    for row in selected_hours:
        local=row["start"].replace(tzinfo=timezone.utc).astimezone(ZONE)
        key=(day.isoformat(),local.hour)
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
    from datetime import date
    coverage=[]
    for key in days:
        d=date.fromisoformat(key)
        expected=(utc_midnight(d+timedelta(days=1))-utc_midnight(d))//HOUR
        coverage.append({"day":key,"complete_hours":week_coverage[key],"calendar_hours":expected})
    return {"days":days,"hours":[{"day":d,"hour":h,"peak":v} for (d,h),v in sorted(week.items())],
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
        if b["state"]!="full" or b["end"]-b["start"]!=STEP or not lo<=b["start"]<b["end"]<=hi:
            continue
        v=b["channels"]["load"]["mean_kw"]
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
        from .history_cache import cached_report
        db=open_db()
        try:
            with db.cursor() as cur:
                cur.execute("SELECT UTC_TIMESTAMP(6) AS utc")
                now=cur.fetchone()["utc"]
        finally:
            db.close()
        def live(a,b):
            return load_history(open_db,devices,a,b,aligned=True)
        report=cached_report(cache_file,live,lo,hi,now)
        if report is not None:
            signature=report.get("power_source_signature")
            if (isinstance(signature,str) and len(signature)==64
                    and all(c in "0123456789abcdef" for c in signature)):
                return {**report,"source_signature":signature}
    return load_history(open_db,devices,lo,hi)


def load_profile(open_db,devices,day):
    from .energy_period_rollup import utc_midnight
    from .energy_rollup_store import read_records
    lo,hi=utc_midnight(day),utc_midnight(day+timedelta(days=1))
    history=profile_history(open_db,devices,lo,hi,os.environ.get("RAKURS_HISTORY_CACHE_FILE"))
    signature=history.get("source_signature")
    records=[]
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
            records=read_records(query,day-timedelta(days=28),day,history["source_cutoff_utc"],signature)
        finally:
            try:
                db.rollback()
            finally:
                db.close()
    ref=references(day,history,records)
    return {"state":history["state"],"start":lo,"end":hi,"method":METHOD,
            "scope":"common_eight_stream_estimate","source_signature":signature,
            "aggregation_verified":False,"estimated":True,
            "covered_seconds":history.get("covered_seconds"),
            "coverage_pct":history.get("coverage_pct"),
            "history_origin":history.get("history_origin","direct_mysql"),
            "materialized_buckets":history.get("materialized_buckets",0),
            "materialized_oldest_refresh_utc":history.get("materialized_oldest_refresh_utc"),
            "frames":[{"t":b["start"]+(b["end"]-b["start"])/2,
                       "interval_start":b["start"],"interval_end":b["end"],"state":b["state"],
                       "v":[b["channels"]["load"]["mean_kw"],None,None,None]}
                      for b in history["buckets"]],**ref}
