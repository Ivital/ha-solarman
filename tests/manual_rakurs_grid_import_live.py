"""Read-only authenticated HTTP/browser acceptance of deployed Grid cache and import API."""
from datetime import datetime, timedelta, timezone
from time import perf_counter
from zoneinfo import ZoneInfo
import re
from urllib.parse import urlsplit
from manual_rakurs_v173_derived import BASE, main, emit, check

def equivalent(data):
    return {k:v for k,v in data.items() if k != "archive_performance"}

def accept(page, _):
    ctx=page.context
    today=datetime.now(ZoneInfo("Europe/Kyiv")).date()
    closed=today-timedelta(days=1)
    def get(path, label):
        t=perf_counter()
        r=ctx.request.get(BASE+path, max_redirects=0, timeout=60000)
        elapsed=round((perf_counter()-t)*1000,2)
        check(r.status==200,label+" HTTP "+str(r.status))
        data=r.json()
        timing=r.headers.get("server-timing","")
        mode=re.search(r'readcache;desc="([^"]+)"',timing)
        mode=mode.group(1) if mode else None
        emit("LIVE_API",case=label,ms=elapsed,mode=mode,state=data.get("state"),
             frames=len(data.get("frames",[])),observed=data.get("observed"),
             end=data.get("end"),cutoff=data.get("cutoff"),timing=timing)
        return data,mode
    def cases(day):
        return [
            ("grid_1",f"/api/v1/grid/day?day={day}&slot=1&method=verified-v1"),
            ("grid_2",f"/api/v1/grid/day?day={day}&slot=2&method=verified-v1"),
            ("grid_state",f"/api/v1/load/profile?day={day}&net=1&grid_state=only"),
        ]
    for label,path in cases(closed):
        data,mode=get(path,label+":first")
        check(data.get("state")=="available",label+" unavailable")
        check(mode in ("hit","miss"),label+" cache missing")
        hit=False
        for n in range(4):
            warm,mode=get(path,label+":repeat"+str(n+1))
            check(warm.get("state")=="available" and equivalent(warm)==equivalent(data),label+" closed day parity")
            if mode=="hit":
                hit=True
                break
        fresh,mode=get(path+"&fresh=1",label+":fresh")
        check(mode=="bypass" and equivalent(fresh)==equivalent(data),label+" bypass parity")
        check(hit,label+" no cache hit")
        emit("CLOSED_DAY_CACHE",case=label,state="PASS")
    for label,path in cases(today):
        data,mode=get(path+"&fresh=1",label+":today")
        check(data.get("state")=="available" and mode=="bypass",label+" today unavailable")
        end=data.get("cutoff") or data.get("end")
        check(isinstance(end,str),label+" missing cutoff")
        stamp=datetime.fromisoformat(end.replace("Z","+00:00"))
        check(stamp.tzinfo is not None,label+" naive cutoff")
        age=(datetime.now(timezone.utc)-stamp).total_seconds()
        emit("CURRENT_DAY_CUTOFF",case=label,age_seconds=round(age,1),cutoff=end)
        check(-60 <= age <= 600,label+" current cutoff outside 10min bound")
        if label != "grid_state":
            frames=data.get("frames",[])
            check(bool(frames),label+" no current frames")
            last=frames[-1].get("t")
            check(isinstance(last,str),label+" missing last frame time")
            observed=datetime.fromisoformat(last.replace("Z","+00:00"))
            check(observed.tzinfo is not None,label+" naive frame time")
            lag=(datetime.now(timezone.utc)-observed).total_seconds()
            emit("CURRENT_DAY_FRAME",case=label,age_seconds=round(lag,1),at=last)
            check(-60 <= lag <= 600,label+" current frame outside 10min bound")
    jobs,_=get("/api/v1/import-jobs","import_jobs")
    check(isinstance(jobs.get("jobs"),list),"import jobs contract")
    emit("IMPORT_READ_API",state="PASS",jobs=len(jobs["jobs"]))
    for n in range(3):
        for route,selector in (("system",".product-health"),("grid",".grid-day")):
            t=perf_counter()
            page.evaluate("(route)=>{location.hash='#/'+route}",route)
            page.locator(selector).first.wait_for(state="visible",timeout=60000)
            if route=="grid":
                page.wait_for_function("""()=>{const x=document.querySelector('.grid-day-body');return !!x?.textContent && !x.textContent.includes('Читання архіву');}""",timeout=60000)
            emit("LIVE_NAVIGATION",cycle=n+1,route=route,ms=round((perf_counter()-t)*1000,2))

if __name__=="__main__":
    main(accept)
    print("GRID_IMPORT_LIVE_ACCEPTANCE=PASS",flush=True)
