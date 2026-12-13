"""Read-only local weather-source diagnostics, never refresh or expose credentials."""
from datetime import datetime,timedelta
import json
import math
import sqlite3
from collections import OrderedDict
from threading import Lock

from . import weather_history as nasa
from . import solar_resource as cams
from . import solar_forecast as met
from . import weather_run

# Publishers create a checked SQLite image and atomically replace the file.
# Cache only immutable scalar aggregates; never cache a connection, report,
# target date, job receipts, forecast state or HTTP response.
_AGGREGATES=OrderedDict()
_AGGREGATE_LOCK=Lock()
_AGGREGATE_MAX=8

def archive_identity(path):
    st=path.stat()
    return (str(path),st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,
            st.st_ctime_ns,st.st_mode,st.st_uid,st.st_gid)

def archive_aggregates(con,table,columns,legacy=False):
    sql=("SELECT count(*),min(stamp),max(stamp),"+",".join(
         "count("+c+"),max(CASE WHEN "+c+" IS NOT NULL THEN stamp END)" for c in columns))
    reliability=",sum(CASE WHEN reliability>0 THEN 1 ELSE 0 END),sum(CASE WHEN reliability<1 THEN 1 ELSE 0 END)"
    row=tuple(con.execute(sql+(reliability if table=="solar" and not legacy else "")+" FROM "+table).fetchone())
    if table=="solar" and legacy and row[0]:
        row+=tuple(con.execute("SELECT "+reliability[1:]+" FROM solar").fetchone())
    return row

def cached_aggregates(con,path,identity,table,columns):
    # A rename between stat and connect can open another generation.
    # In that case read the open snapshot but do not reuse or publish a cache entry.
    key=(identity,table,tuple(columns))
    if archive_identity(path)!=identity:
        return archive_aggregates(con,table,columns)
    with _AGGREGATE_LOCK:
        row=_AGGREGATES.get(key)
        if row is not None:
            _AGGREGATES.move_to_end(key)
    if row is not None:
        return row
    row=archive_aggregates(con,table,columns)
    if archive_identity(path)==identity:
        with _AGGREGATE_LOCK:
            _AGGREGATES[key]=row
            _AGGREGATES.move_to_end(key)
            while len(_AGGREGATES)>_AGGREGATE_MAX:
                _AGGREGATES.popitem(last=False)
    return row

def archive_status(path,table,columns,target_day,legacy=False,*,field_targets=None):
    result={"state":"unavailable","fields":[],"days":[]}
    # All identifiers are internal constants, not request input.
    try:
        identity=archive_identity(path)
        con=nasa.connect_read(path)
    except FileNotFoundError:return {**result,"state":"not_imported"}
    except (OSError,ValueError,sqlite3.Error):return result
    try:
        row=(archive_aggregates(con,table,columns,legacy=True) if legacy else
             cached_aggregates(con,path,identity,table,columns))
        count,first,last=row[:3]
        if not count:return {**result,"state":"no_data"}
        expected=(last-first)//3600+1
        target=nasa.utc_day_start(target_day+timedelta(days=1))-3600
        fields=[]
        for i,c in enumerate(columns):
            available,latest=row[3+2*i:5+2*i]
            field_day=(field_targets or {}).get(c,target_day)
            field_target=nasa.utc_day_start(field_day+timedelta(days=1))-3600
            fields.append({"field":c,"available":available,"missing":expected-available,
                           "target_utc":nasa.iso(field_target),
                           "target_extension_days":(field_day-target_day).days,
                           "current_to_target":latest is not None and latest>=field_target,
                           "coverage_pct":round(100*available/expected,4),
                           "latest_utc":nasa.iso(latest) if latest is not None else None,
                           "hours_behind_target":max(0,(field_target-latest)//3600) if latest is not None else None})
        # Recent expected UTC days, even if the archive has no records there.
        recent_day=max([target_day,*((field_targets or {}).values())])
        # Preserve the existing 90-day common-target series; the extra
        # meteorology days are additive and must not look like missing solar.
        lo=nasa.utc_day_start(target_day-timedelta(days=89))
        hi=nasa.utc_day_start(recent_day+timedelta(days=1))
        grouped={r[0]:r[1:] for r in con.execute(
            "SELECT stamp/86400,count(*),"+",".join("count("+c+")" for c in columns)+
            " FROM "+table+" WHERE stamp>=? AND stamp<? GROUP BY stamp/86400",(lo,hi))}
        days=[]
        extension=[]
        for stamp in range(lo,hi,86400):
            counts=grouped.get(stamp//86400,(0,)*(len(columns)+1))
            day=datetime.fromtimestamp(stamp,nasa.UTC).date()
            item={"date":day.isoformat(),"rows":counts[0],"expected":24,
                  "fields":dict(zip(columns,counts[1:]))}
            if day<=target_day:days.append(item)
            else:
                item["expected_fields"]=[c for c in columns if day<=(field_targets or {}).get(c,target_day)]
                extension.append(item)
        # Coverage to each field's own expected publication target; the
        # common archive extent is not the denominator for this indicator.
        for field in fields:
            c=field["field"]
            end=(field_targets or {}).get(c,target_day)
            start=end-timedelta(days=89)
            start_stamp=nasa.utc_day_start(start)
            end_stamp=nasa.utc_day_start(end+timedelta(days=1))
            index=columns.index(c)+1
            available=sum(grouped.get(stamp//86400,(0,)*(len(columns)+1))[index]
                          for stamp in range(start_stamp,end_stamp,86400))
            expected_target=90*24
            field["target_window"]={"first_utc":nasa.iso(start_stamp),"end_exclusive_utc":nasa.iso(end_stamp),
                "expected_hours":expected_target,"available_hours":available,
                "missing_hours":expected_target-available,
                "coverage_pct":round(100*available/expected_target,4),
                "state":"complete" if available==expected_target else "missing" if not available else "partial"}
        target_state="current" if all(f["current_to_target"] for f in fields) else "lagging"
        target_coverage="complete" if all(f["target_window"]["state"]=="complete" for f in fields) else "partial"
        reliability=None
        if table=="solar":
            valid,below=row[3+2*len(columns):]
            reliability={"usable_hours":valid,"below_one_hours":below,"zero_hours":count-valid}
        return {"state":"complete" if count==expected and last>=target and all(f["missing"]==0 for f in fields) else "partial",
                "rows":count,"expected_hours":expected,"missing_hours":expected-count,
                "first_utc":nasa.iso(first),"last_utc":nasa.iso(last),"target_utc":nasa.iso(target),
                "fields":fields,"days":days,"reliability":reliability,
                "freshness_state":target_state,"target_coverage_state":target_coverage,
                **({"recent_meteorology_days":extension} if field_targets else {})}
    except (OSError,ValueError,sqlite3.Error,TypeError):return result
    finally:con.close()

def forecast_cache_status(now,path=None):
    # No forecast() call: reading status never contacts MET or changes cache.
    result={"state":"unavailable","provider":"MET Norway","future_hours":0}
    try:
        config=met.load_config()
        if not config or config.get("provider")!="met_norway":
            return {**result,"state":"not_configured"}
        with (path or met.MET_CACHE).open(encoding="utf-8") as stream:
            raw=stream.read(2_000_001)
        if len(raw)>2_000_000:return result
        cache=json.loads(raw)
        identity=[math.trunc(config["latitude"]*10000)/10000,
                  math.trunc(config["longitude"]*10000)/10000,config["contact"]]
        if cache.get("identity")!=identity:return result
        def safe_time(value):
            return nasa.iso(value) if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and 0<value<4102444800 else None
        result.update(updated_at_utc=safe_time(cache.get("at")),attempted_at_utc=safe_time(cache.get("attempted_at")),
                      retry_at_utc=safe_time(cache.get("next")))
        if cache.get("error"):
            reason=cache.get("reason_code")
            result["reason_code"]=reason if reason in {"refresh_interrupted","provider_throttle","provider_denied","provider_http_error","provider_connection","provider_payload"} else "cached_failure"
            return {**result,"state":"error"}
        if not cache.get("payload"):return result
        hours=met.model_met(cache["payload"],now)
        return {**result,"state":"available" if hours else "expired","future_hours":len(hours)}
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return result

def report(now=None,nasa_path=None,cams_path=None,met_path=None,legacy=False):
    now=datetime.now(nasa.UTC) if now is None else now
    today=now.astimezone(nasa.UTC).date()
    meteorology_target=today-timedelta(days=nasa.MET_LAG_DAYS)
    solar_target=today-timedelta(days=nasa.FULL_LAG_DAYS)
    return {"checked_at_utc":nasa.iso(now.timestamp()),
            "nasa":archive_status(nasa_path or nasa.DB,"weather",nasa.COLS,solar_target,legacy=legacy,field_targets={k:meteorology_target for k in nasa.MET_COLS}),
            "cams":archive_status(cams_path or cams.DB,"solar",cams.COLS,today-timedelta(days=1),legacy=legacy),
            "met":forecast_cache_status(now.timestamp(),met_path),
            "jobs":{kind:weather_run.read_receipt(kind,now) for kind in weather_run.KINDS}}
