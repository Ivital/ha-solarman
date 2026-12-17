"""Measure real installed Grid handlers versus temporary materialized payloads."""
from datetime import datetime,timedelta,timezone
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch
from zoneinfo import ZoneInfo
import json,sys
from standalone import app as m
from standalone.paired_snapshot import physical_pair
import grid_report_materialized as cache

def emit(label, **values):
    print(label,json.dumps(values,ensure_ascii=False,default=str),flush=True)

def check(condition,message):
    if not condition:
        raise RuntimeError(message)

def identity(devices):
    if physical_pair(devices) is None:
        return None
    return sha256(cache.canonical(m.serialize(sorted(devices,key=lambda d:d["slot_no"])))).hexdigest()

def normalized(report):
    return {k:v for k,v in report.items() if k!="archive_performance"}

def main():
    root=Path(sys.argv[1])
    check(root.is_dir() and not any(root.iterdir()),"Expected empty temporary cache")
    code=cache.code_signature(Path(m.__file__).parent)
    real=m.cached_grid_report
    original_open=m.open_db
    def read_only():
        db=original_open()
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
            return db
        except BaseException:
            db.close()
            raise
    def materialized(kind,day,devices,loader,*,slot=None):
        hit=cache.read(root,kind,day,slot,identity(devices),code,
                       fresh=m.request.args.get("fresh")=="1")
        if hit is not None:
            m.g.read_cache_state="materialized_grid"
            return hit
        return real(kind,day,devices,loader,slot=slot)
    with patch.object(m,"open_db",read_only),patch.object(m,"cached_grid_report",materialized):
        with m.app.app_context():
            ident=identity(m.parallel_registered_devices())
        check(bool(ident),"Unverified commissioned pair")
        today=datetime.now(ZoneInfo("Europe/Kyiv")).date()
        for day in (today-timedelta(days=1),today):
            for slot in (1,2,None):
                kind="verified_grid_day" if slot else "verified_grid_state"
                url=(f"/api/v1/grid/day?day={day}&slot={slot}&method=verified-v1" if slot else
                     f"/api/v1/load/profile?day={day}&net=1&grid_state=only")
                def request(fresh=False):
                    start=perf_counter()
                    with m.app.test_request_context(url+("&fresh=1" if fresh else "")):
                        response=(m.grid_day if slot else m.load_profile)()
                        report=response.get_json()
                        mode=m.g.get("read_cache_state")
                    elapsed=round((perf_counter()-start)*1000,2)
                    check(response.status_code==200 and report.get("state")=="available","Grid report unavailable")
                    return report,mode,elapsed
                generated=datetime.now(timezone.utc)
                report,mode,cold=request(True)
                check(mode=="bypass","Fresh bypass missing")
                check(cache.publish(root,kind,day,slot,ident,code,generated,report),"Publish refused")
                path=cache.key_path(root,kind,day,slot)
                times=[]
                for i in range(3):
                    got,mode,ms=request()
                    check(mode=="materialized_grid" and got==report,"Materialized parity failed")
                    times.append(ms)
                check(cache.read(root,kind,day,slot,ident,code,fresh=True) is None,"Fresh cache hit")
                check(cache.read(root,kind,day,slot,"different",code) is None,"Identity mismatch accepted")
                check(cache.read(root,kind,day,slot,ident,"different") is None,"Code mismatch accepted")
                check(cache.read(root,kind,day,slot,ident,code,
                      now=datetime.now(timezone.utc)+timedelta(seconds=121)) is None,"Expired cache accepted")
                if day!=today:
                    fresh,mode,_=request(True)
                    check(mode=="bypass" and normalized(fresh)==normalized(report),"Closed day fresh parity failed")
                raw=path.read_bytes()
                path.write_bytes(b'{"invalid":true}')
                check(cache.read(root,kind,day,slot,ident,code) is None,"Corrupt cache accepted")
                path.write_bytes(raw)
                emit("GRID_MATERIALIZED_AB",day=day,slot=slot,cold_ms=cold,
                     materialized_median_ms=round(median(times),2),hits_ms=times,
                     bytes=len(raw),exact=True,cutoff=report.get("cutoff") or report.get("end"),
                     freshness_and_identity_gates="PASS")
        with m.app.app_context():
            check(identity(m.parallel_registered_devices())==ident,"Device registration changed")
    print("GRID_MATERIALIZED_PROTOTYPE=PASS MYSQL_PERSISTENT_WRITES=0 MODBUS_COMMANDS_SENT=0",flush=True)

if __name__=="__main__":
    main()
