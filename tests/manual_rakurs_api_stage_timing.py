"""Read-only authenticated endpoint timing, bounded to two concurrent GETs.

The installed service already emits Server-Timing. Compare server stages with
client elapsed time; do not increase service load with a stress benchmark.
No configuration, telemetry or import writes (normal login only).
"""
import json
import statistics
from collections import defaultdict
from manual_rakurs_v173_derived import main, emit

DAY="2026-12-16"
START="2026-12-15T15:49:41.894999Z"
END="2026-12-16T15:49:41.894999Z"
CURSOR="2026-12-16T10:30:59.526284Z"
TARGETS=[
 ("snapshot","/parallel/snapshot?paired=1&mppt=1&generator=1"),
 ("comparison","/parallel/comparison?start="+START+"&end="+END),
 ("frame","/parallel/frame?mode=prior&group=overview&at="+CURSOR),
 ("grid","/grid/day?day="+DAY+"&slot=1&method=verified-v1"),
 ("load","/load/profile?net=1&day="+DAY),
 ("grid_state","/load/profile?net=1&grid_state=only&day="+DAY),
 ("hourly","/energy/hourly?day="+DAY+"&compare=0&method=branch-calendar-v1"),
]
READ=r"""async targets => {
 async function get([name,path]){
  const start=performance.now(), abort=new AbortController();
  const timer=setTimeout(()=>abort.abort(),20000);
  try{
   const r=await fetch('/api/v1'+path,{credentials:'same-origin',cache:'no-store',signal:abort.signal});
   const headers=performance.now();
   const text=await r.text(), received=performance.now();
   let obj=null, parseError=false;
   try{obj=JSON.parse(text)}catch(_){parseError=true}
   const timing=r.headers.get('server-timing')||'';
   const stages={};
   for(const entry of timing.split(',')){
    const [key,...parts]=entry.trim().split(';');
    for(const part of parts){
     const m=part.trim().match(/^dur=([\d.]+)$/);
     if(m)stages[key]=Number(m[1]);
    }
   }
   const counts={};
   for(const k of ['frames','hours','points','plot','days','devices']){
    if(Array.isArray(obj?.[k]))counts[k]=obj[k].length;
   }
   return {name,status:r.status,headers_ms:Math.round(headers-start),
     response_ms:Math.round(received-start),parse_ms:Math.round(performance.now()-received),
     bytes:new TextEncoder().encode(text).length,stages,server_timing:timing,
     state:obj?.state??null,reason:obj?.reason??null,counts,
     paired_state:obj?.paired_snapshot?.state??null,
     batch:obj?.paired_snapshot?.batch_id??null,parse_error:parseError};
  }catch(e){return {name,status:null,error:e.name,response_ms:Math.round(performance.now()-start)}}
  finally{clearTimeout(timer)}
 }
 return Promise.all(targets.map(get));
}"""

def accept(page,responses):
    # Use the existing read-only browser guard; no login secrets are logged.
    page.locator(".v7-host").wait_for(timeout=60000)
    origin=page.evaluate("()=>performance.timeOrigin")
    page.evaluate("()=>location.hash='#/events'")
    page.locator(".events-list").first.wait_for(state="attached",timeout=60000)
    page.wait_for_timeout(1200)
    results=defaultdict(list)
    def measure(label, group):
        for item in page.evaluate(READ,group):
            item["pass"]=label
            results[item["name"]].append(item)
            emit("API_STAGE",**item)
        page.wait_for_timeout(400)
    emit("AUDIT_SCOPE",day=DAY,start=START,end=END,max_concurrency=2,
         note="Two serial passes and one paired pass; no stress test. Historical analytical day and current live snapshot.")
    for pass_no in (1,2):
        for target in TARGETS:
            measure("serial"+str(pass_no),[target])
    for i in range(0,len(TARGETS),2):
        measure("paired",TARGETS[i:i+2])
    for name,rows in results.items():
        ok=[r for r in rows if r.get("status")==200 and not r.get("parse_error")]
        stages=sorted({k for r in ok for k in r["stages"]})
        emit("API_SUMMARY",name=name,count=len(rows),http200=len(ok),
             unavailable=sum(r.get("state")=="unavailable" or r.get("paired_state")=="unavailable" for r in ok),
             serial_ms=[r["response_ms"] for r in rows if r["pass"].startswith("serial")],
             paired_ms=[r["response_ms"] for r in rows if r["pass"]=="paired"],
             stage_median_ms={k:round(statistics.median(r["stages"][k] for r in ok if k in r["stages"]),1) for k in stages},
             statuses=[r.get("status") for r in rows])
    assert page.evaluate("()=>performance.timeOrigin")==origin
    print("RAKURS_API_STAGE_TIMING=COMPLETE",flush=True)

if __name__=="__main__":
    main(accept)
