"""V103.1: persistent derived history, bounded refresh, no MySQL writes.

Canonical UTC buckets only. Every cached bucket is tagged with its mapping
signature and calculation time. A refresh atomically updates the tail and a
bounded historical range; a mapping change replaces the incompatible snapshot.
The API may use a cache only with fresh coverage and a live matching signature.
Off-grid and unavailable ranges retain the original calculation.
"""
import argparse
import json
import sqlite3
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from time import monotonic
import os
from . import history_materialized as m
from .common_power_history import load_history

SCHEMA="rakurs-history-cache-v103-1"
STEP=m.STEP
S=300
MAX_DAYS=7
MAX_AGE=timedelta(hours=3)
TAIL=timedelta(minutes=30)
RECHECK=timedelta(hours=6)
MAX_LIVE_TAIL=timedelta(minutes=20)
DEFAULT_PATH=Path("/var/cache/rakurs-history/history.sqlite3")


def connect(path,readonly=False):
    path=Path(path)
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro" if readonly else str(path),
                       uri=readonly,timeout=2)
    if not readonly:
        try:
            # The web service has a read-only filesystem sandbox. A rollback
            # journal avoids requiring the reader to create WAL sidecars.
            db.execute("PRAGMA journal_mode=DELETE")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS cache_meta (
                id INTEGER PRIMARY KEY CHECK(id=1),
                schema_id TEXT NOT NULL, signature TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cache_bucket (
                tick INTEGER PRIMARY KEY, refreshed INTEGER NOT NULL, payload TEXT NOT NULL
            );
            """)
        except BaseException:
            db.close()
            raise
    return db


def epoch(t):
    return int((t-m.EPOCH)//timedelta(seconds=1))


def metadata(db):
    row=db.execute("SELECT schema_id,signature FROM cache_meta WHERE id=1").fetchone()
    if row and row[0]!=SCHEMA:
        raise ValueError("Incompatible cache schema")
    return row[1] if row else None


def ranges(lo,hi,step=RECHECK):
    while lo<hi:
        end=min(hi,lo+step)
        yield lo,end
        lo=end


# The import worker records historical replay provenance in the same MySQL
# transaction as primary data. A V1 bucket depends on both adjacent 120s
# brackets, not only measurements inside its five-minute interval.
REPLAY_BRACKET=timedelta(seconds=120)
REPLAY_EVENT_LIMIT=10000

def replay_events(open_db,lo,hi,oldest):
    from pymysql import MySQLError
    db=open_db()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION READ ONLY")
            cur.execute("SELECT /*+ MAX_EXECUTION_TIME(1500) */ observed_at_utc, "
                        "MAX(replayed_at_utc) AS replayed_at_utc "
                        "FROM rakurs_historical_replay_evidence "
                        "WHERE device_id IN (1,2) AND observed_at_utc BETWEEN %s AND %s "
                        "AND replayed_at_utc >= %s GROUP BY observed_at_utc "
                        "ORDER BY observed_at_utc LIMIT 10001",
                        (lo-REPLAY_BRACKET,hi+REPLAY_BRACKET,
                         m.EPOCH+timedelta(seconds=oldest)))
            events=list(cur.fetchall())
        if len(events)>REPLAY_EVENT_LIMIT:raise ValueError("Replay event limit")
        return events
    except MySQLError as exc:
        raise ValueError("Replay provenance unavailable") from exc
    finally:
        try:db.rollback()
        finally:db.close()

def dirty_ticks(entries,events):
    """Conservative comparison at the cache's whole-second precision."""
    versions=dict(entries)
    dirty=set()
    for event in events:
        observed,replayed=event["observed_at_utc"],event["replayed_at_utc"]
        first=m.tick(m.floor_grid(observed-REPLAY_BRACKET-timedelta(microseconds=1)))
        last=m.tick(m.floor_grid(observed+REPLAY_BRACKET))
        for key in range(first,last+S,S):
            if key in versions and epoch(replayed)>=versions[key]:
                dirty.add(key)
    return sorted(dirty)

def replay_spans(keys,max_buckets=12):
    """Coalesce adjacent canonical buckets, at most one hour per source read."""
    spans=[]
    for key in keys:
        if spans and key==spans[-1][1] and spans[-1][1]-spans[-1][0]<max_buckets*S:
            spans[-1]=(spans[-1][0],key+S)
        else:spans.append((key,key+S))
    return [(m.EPOCH+timedelta(seconds=a),m.EPOCH+timedelta(seconds=b)) for a,b in spans]

def refresh(db,loader,now,days=MAX_DAYS,*,replay_probe=None):
    if not 1<=days<=MAX_DAYS:
        raise ValueError("Invalid retention")
    hi=m.floor_grid(now-timedelta(minutes=3))
    lo=hi-timedelta(days=days)
    existing=metadata(db)
    old=db.execute("SELECT MIN(tick),MAX(tick) FROM cache_bucket").fetchone()
    # Bootstrap the last 24 hours; extend backwards in bounded six-hour
    # steps on subsequent invocations. Refresh one oldest block every run.
    tail_start=max(lo,hi-TAIL)
    if old[1] is not None:
        tail_start=max(lo,min(tail_start,m.EPOCH+timedelta(seconds=old[1]+S)))
        # Long downtime cannot trigger an unbounded read on one timer run.
        tail_start=max(tail_start,hi-timedelta(days=1))
    else:
        tail_start=max(lo,hi-timedelta(days=1))
    def build(a,b):
        report=loader(a,b)
        return m.checked_rows(report,a,b)
    sig,tail=build(max(tail_start,hi-TAIL),hi)
    pending=list(tail)
    # On mapping changes never mix old and new derived measurements.
    replace=existing!=sig or old[1] is None
    if replace:
        tail_start=max(lo,hi-timedelta(days=1))
    for a,b in ranges(tail_start,max(tail_start,hi-TAIL)):
        s,rows=build(a,b)
        if s!=sig: raise ValueError("Mapping changed during refresh")
        pending.extend(rows)
    if not replace:
        first=m.EPOCH+timedelta(seconds=old[0])
        if first>lo:
            a=max(lo,first-RECHECK)
            s,rows=build(a,first)
            if s!=sig: raise ValueError("Mapping changed during backfill")
            pending.extend(rows)
        # Repair a bounded interior hole after an interrupted refresh or
        # extended downtime, before normal rotating revalidation.
        existing_ticks=[row[0] for row in db.execute(
            "SELECT tick FROM cache_bucket WHERE tick>=? AND tick<? ORDER BY tick",
            (m.tick(lo),m.tick(tail_start)))]
        gap=next(((a+S,b) for a,b in zip(existing_ticks,existing_ticks[1:])
                  if b>a+S),None)
        if gap:
            a=m.EPOCH+timedelta(seconds=gap[0])
            b=min(a+RECHECK,m.EPOCH+timedelta(seconds=gap[1]))
            s,rows=build(a,b)
            if s!=sig: raise ValueError("Mapping changed during repair")
            pending.extend(rows)
        # Revalidate oldest historical buckets, even after backfill completes.
        # Late decoder writes are picked up on this bounded rotating scan.
        priority=[]
        if replay_probe is not None:
            entries=db.execute("SELECT tick,refreshed FROM cache_bucket WHERE tick>=? AND tick<? ORDER BY tick",
                               (m.tick(lo),m.tick(tail_start))).fetchall()
            if entries:
                events=replay_probe(lo,tail_start,min(v for _,v in entries))
                priority=replay_spans(dirty_ticks(entries,events))
        if priority:
            a,b=priority[0]
            s,rows=build(a,b)
            if s!=sig:raise ValueError("Mapping changed during replay repair")
            pending.extend(rows)
        else:
            item=db.execute("SELECT tick FROM cache_bucket WHERE tick>=? AND tick<? "
                            "ORDER BY refreshed,tick LIMIT 1",
                            (m.tick(lo),m.tick(tail_start))).fetchone()
            if item:
                a=m.EPOCH+timedelta(seconds=item[0])
                b=min(tail_start,a+RECHECK)
                s,rows=build(a,b)
                if s!=sig: raise ValueError("Mapping changed during recheck")
                pending.extend(rows)
    # All source reads have succeeded before any visible update.
    with db:
        if replace:
            db.execute("DELETE FROM cache_bucket")
        db.execute("INSERT OR REPLACE INTO cache_meta VALUES (1,?,?)",(SCHEMA,sig))
        db.executemany("INSERT OR REPLACE INTO cache_bucket VALUES (?,?,?)",
                       [(key,epoch(now),payload) for key,payload in pending])
        db.execute("DELETE FROM cache_bucket WHERE tick<? OR tick>=?",(m.tick(lo),m.tick(hi)))
    first_tick,last_tick,count=db.execute(
        "SELECT MIN(tick),MAX(tick),COUNT(*) FROM cache_bucket").fetchone()
    return {"signature":sig,"first":m.EPOCH+timedelta(seconds=first_tick),
            "last":m.EPOCH+timedelta(seconds=last_tick+S),"target_first":lo,"stored_buckets":count,
            "refreshed_buckets":len({key for key,_ in pending}),"mapping_rebuilt":replace}


def read_fresh(db,lo,hi,signature,now,*,include_refresh=False):
    first,last=m.tick(lo),m.tick(hi)
    if not first<last or last-first>MAX_DAYS*86400:
        raise ValueError("Invalid cache range")
    db.execute("BEGIN")
    try:
        if metadata(db)!=signature:
            raise ValueError("Cache mapping mismatch")
        rows=db.execute("SELECT tick,refreshed,payload FROM cache_bucket "
                        "WHERE tick>=? AND tick<? ORDER BY tick",(first,last)).fetchall()
        expected=range(first,last,S)
        cutoff=epoch(now-MAX_AGE)
        if len(rows)!=len(expected) or any(r[0]!=key or not cutoff<=r[1]<=epoch(now)
                                           for r,key in zip(rows,expected)):
            raise ValueError("Missing or expired cache coverage")
        result=([json.loads(r[2]) for r in rows], min(r[1] for r in rows))
        return (*result,[(r[0],r[1]) for r in rows]) if include_refresh else result
    finally:
        db.rollback()


def as_decimal(v):
    return D(str(v))


def restored_bucket(row):
    # Preserve the original Decimal representation for app.serialize.
    b=dict(row)
    for k in ("start","end"):
        b[k]=datetime.fromisoformat(b[k].replace("Z","+00:00")).replace(tzinfo=None)
    for k in ("covered_seconds","expected_seconds"):
        b[k]=as_decimal(b[k])
    b["channels"]={k:{n:as_decimal(v) if v is not None else None for n,v in ch.items()}
                   for k,ch in b["channels"].items()}
    b["aligned_values"]={k:as_decimal(v) if v is not None else None
                         for k,v in b["aligned_values"].items()}
    if "branch_values" in b:
        b["branch_values"]={k:as_decimal(v) if v is not None else None for k,v in b["branch_values"].items()}
    if "generator_mean_kw" in b and b["generator_mean_kw"] is not None:
        b["generator_mean_kw"]=as_decimal(b["generator_mean_kw"])
    office=b.get("office_load")
    if isinstance(office,dict):
        mean=as_decimal(office["mean_kw"]) if office.get("mean_kw") is not None else None
        if office.get("state") not in ("full","missing") or (mean is None)!=(office.get("state")=="missing") or \
                (mean is not None and (not mean.is_finite() or mean<0)):
            raise ValueError("Invalid cached office load")
        b["office_load"]={**office,"mean_kw":mean}
    return b


def cached_report(path,loader,lo,hi,now,*,utc_grid=False,replay_probe=None):
    """Return None for cache miss; never round operator-selected bounds.

    The caller supplies a live bounded loader, so the source mapping is checked
    against current MySQL evidence and the final few minutes are not cached.
    """
    if utc_grid:
        if lo.tzinfo is not None:
            return None
        grid_lo=m.floor_grid(lo)
        if grid_lo<lo:
            grid_lo+=STEP
    else:
        try:
            m.tick(lo)
        except ValueError:
            return None
        grid_lo=lo
    hi=min(hi,now)
    if not lo<hi or hi-lo<=MAX_LIVE_TAIL:
        return None
    try:
        db=connect(path,readonly=True)
        try:
            latest=db.execute("SELECT MAX(tick) FROM cache_bucket").fetchone()[0]
            if latest is None: return None
            split=min(m.floor_grid(hi-STEP),m.EPOCH+timedelta(seconds=latest+S))
            if not grid_lo<split<hi or hi-split>MAX_LIVE_TAIL:
                return None
            # A short current source query validates mapping and fills tail.
            tail=loader(split,hi)
            if tail["first"]!=split or tail["last"]!=hi:
                return None
            if replay_probe is None:
                rows,oldest=read_fresh(db,grid_lo,split,tail["source_signature"],now)
                entries=[]
            else:
                rows,oldest,entries=read_fresh(db,grid_lo,split,tail["source_signature"],now,include_refresh=True)
        finally:
            db.close()
        head=[]
        if grid_lo!=lo:
            edge=loader(lo,grid_lo)
            if (edge["first"]!=lo or edge["last"]!=grid_lo
                    or edge["source_signature"]!=tail["source_signature"]
                    or len(edge["buckets"])!=1):
                return None
            head=edge["buckets"]
        restored=[restored_bucket(b) for b in rows]
        m.checked_rows({**tail,"first":grid_lo,"last":split,"buckets":restored},grid_lo,split)
        for b in restored:
            duration=b["expected_seconds"]; support=b["covered_seconds"]
            if (duration!=D(300) or not support.is_finite() or not D(0)<=support<=duration
                or b["state"]!=("full" if support==duration else "partial" if support else "missing")):
                raise ValueError("Invalid cached interval coverage")
            for ch,c in b["channels"].items():
                pos,neg,mean=(c[k] for k in ("positive_kwh","negative_kwh","mean_kw"))
                if any(v is not None and not v.is_finite() for v in (pos,neg,mean)):
                    raise ValueError("Invalid cached quantity")
                if support:
                    if pos is None or neg is None or min(pos,neg)<0:
                        raise ValueError("Invalid cached energy")
                    if b["state"]=="full" and (mean is None or abs(mean-(pos-neg)*3600/duration)>D("0.0000001")):
                        raise ValueError("Invalid cached power")
            if any(v is not None and not v.is_finite() for v in b["aligned_values"].values()):
                raise ValueError("Invalid cached aligned value")
        dirty=[]
        if replay_probe is not None:
            dirty=dirty_ticks(entries,replay_probe(grid_lo,split,oldest))
            spans=replay_spans(dirty)
            # Do not hide a large replay behind an unbounded HTTP request.
            # Returning None requests the existing direct MySQL fallback.
            if len(dirty)>72 or len(spans)>6:return None
            for a,b in spans:
                fresh=loader(a,b)
                signature,_=m.checked_rows(fresh,a,b)
                if signature!=tail["source_signature"]:return None
                offset=(m.tick(a)-m.tick(grid_lo))//S
                restored[offset:offset+len(fresh["buckets"])]=fresh["buckets"]
        buckets=head+restored+tail["buckets"]
        covered=sum((b["covered_seconds"] for b in buckets),D(0))
        duration=sum((b["expected_seconds"] for b in buckets),D(0))
        out={**tail,"first":lo,"last":hi,"buckets":buckets,
             "covered_seconds":covered,"excluded_seconds":duration-covered,
             "coverage_pct":covered*100/duration,
             "state":"estimated" if covered else "unavailable",
             "history_origin":"materialized_with_live_tail",
             "materialized_buckets":len(rows)-len(dirty),
             **({"replay_revalidated_buckets":len(dirty)} if replay_probe is not None else {}),
             "materialized_oldest_refresh_utc":m.EPOCH+timedelta(seconds=oldest)}
        if utc_grid:
            out["history_grid"]="utc5_clipped_v1"
        # Source row counts from the tail alone are not whole-range counts.
        out.pop("streams",None)
        out.pop("soc_sources",None)
        out.pop("performance",None)
        return out
    except (sqlite3.Error,ValueError,KeyError,TypeError,ArithmeticError):
        return None


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sqlite",type=Path,default=DEFAULT_PATH)
    p.add_argument("--days",type=int,default=MAX_DAYS)
    p.add_argument("--benchmark",action="store_true")
    args=p.parse_args()
    from .app import app,open_db,parallel_registered_devices
    with app.app_context():
        db=open_db()
        try:
            with db.cursor() as cur:
                cur.execute("SELECT UTC_TIMESTAMP(6) AS utc")
                now=cur.fetchone()["utc"]
        finally:
            db.close()
        devices=parallel_registered_devices()
        def loader(a,b):
            return load_history(open_db,devices,a,b,aligned=True)
        cache=connect(args.sqlite)
        try:
            t=monotonic()
            info=refresh(cache,loader,now,args.days,replay_probe=lambda a,b,t:replay_events(open_db,a,b,t))
            print(m.canonical_json({**info,"refresh_seconds":round(monotonic()-t,3)}),flush=True)
            if args.benchmark:
                hi=m.floor_grid(now-timedelta(minutes=3))
                lo=hi-timedelta(hours=24)
                t=monotonic()
                report=cached_report(args.sqlite,loader,lo,hi,now)
                elapsed=monotonic()-t
                if report is None:
                    raise ValueError("Cache integration miss")
                ref_lo=hi-timedelta(hours=1)
                reference=loader(ref_lo,hi)
                assert report["buckets"][-12:]==reference["buckets"],"Independent hour mismatch"
                assert len(report["buckets"])==288
                print("CACHE_INTEGRATION_SECONDS",round(elapsed,3))
                print("CACHE_MATERIALIZED_BUCKETS",report["materialized_buckets"])
                print("REFERENCE_EXACT_1H=PASS")
                # Exercise the candidate's actual Flask handler, not just
                # the SQLite reader. No network/auth configuration changes.
                from .app import history_range,serialize
                os.environ["RAKURS_HISTORY_CACHE_FILE"]=str(args.sqlite)
                def api(a,b,grid=False):
                    with app.test_request_context("/api/v1/history/range",query_string={
                            "net":"1","method":"aligned-v1","key":"load_power",
                            "start":serialize(a),"end":serialize(b),
                            **({"grid":"utc5"} if grid else {})}):
                        t=monotonic()
                        response=history_range()
                        elapsed=monotonic()-t
                        assert response.status_code==200
                        return response.get_json(),elapsed
                result,api_seconds=api(lo,hi)
                assert result.get("history_origin")=="materialized_with_live_tail"
                assert len(result["buckets"])==288
                assert result["buckets"][-12:]==serialize(reference["buckets"])
                assert result["source_signature"]==report["source_signature"]
                custom_lo=ref_lo+timedelta(seconds=13)
                custom,custom_seconds=api(custom_lo,hi)
                assert custom.get("history_origin")!="materialized_with_live_tail"
                assert custom["first"]==serialize(custom_lo)
                assert custom["last"]==serialize(hi)
                print("API_CACHE_SECONDS",round(api_seconds,3))
                print("API_OFF_GRID_SECONDS",round(custom_seconds,3))
                print("API_EXACT_RANGE_FALLBACK=PASS")
                a=lo+timedelta(seconds=13)
                b=hi+timedelta(seconds=13)
                clipped,clipped_seconds=api(a,b,grid=True)
                assert clipped.get("history_grid")=="utc5_clipped_v1"
                assert clipped["first"]==serialize(a) and clipped["last"]==serialize(b)
                assert len(clipped["buckets"])==289
                assert clipped["buckets"][0]==serialize(loader(a,lo+STEP)["buckets"][0])
                assert clipped["buckets"][-1]==serialize(loader(hi,b)["buckets"][0])
                assert clipped["buckets"][1:-1]==result["buckets"][1:]
                print("API_UTC_GRID_CLIPPED_SECONDS",round(clipped_seconds,3))
                print("API_UTC_GRID_EXACT_EDGES=PASS")
                print("RAKURS_V103_1_CACHE=PASS")
            print("MYSQL_WRITES=0")
        finally:
            cache.close()


if __name__=="__main__":
    main()
