"""Live authenticated HTTPS test: two waves of four GETs, no retries.
Only normal login POST may write authentication metadata. No cookies or
credentials persisted, no operational writes, no load generator loop.
"""
import asyncio
import getpass
import json
import sys
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo
from playwright.async_api import async_playwright

BASE="https://rakurs.zakryttya.org.ua"
DAY="2026-12-06"

class Form(HTMLParser):
    csrf=None
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=="input" and a.get("name")=="csrf":
            self.csrf=a.get("value")

def emit(label,value):
    print(label,json.dumps(value,ensure_ascii=False),flush=True)

def check(name,d):
    assert isinstance(d,dict)
    if name.startswith("snapshot"):
        assert len(d["devices"])==2 and d["aggregation_verified"] is False
        assert d["paired_snapshot"]["state"]=="available"
    elif name=="load":
        assert d["state"]=="estimated" and d["aggregation_verified"] is False
        assert len(d["frames"])==288
        assert all((f["v"][0] is not None)==(f["state"]=="full") for f in d["frames"])
    elif name=="battery":
        e=d["common_energy_estimate"]
        assert e["state"]=="estimated" and e["aggregation_verified"] is False
    elif name=="inverter":
        assert d["state"]=="available" and len(d["inverters"])==2
    elif name=="anomaly":
        assert d["state"]=="available" and d["sample_state"]=="available"
        assert d["physical_fault_verified"] is False
    elif name=="common_history":
        assert d["state"]=="estimated" and d["aggregation_verified"] is False
        assert len(d["buckets"])==288
    elif name=="history":
        assert d["point_format"]=="compact-v1" and 0<len(d["points"])<=1000
    else:
        raise ValueError("unknown test")

async def main():
    cg=Path(sys.argv[1])
    limit=int((cg/"memory.max").read_text().strip())
    assert limit>0
    def memory():
        return int((cg/"memory.current").read_text())
    def events():
        return {k:int(v) for k,v in (l.split() for l in (cg/"memory.events").read_text().splitlines())}
    async with async_playwright() as p:
        ctx=await p.request.new_context(base_url=BASE,timeout=20000,
                   ignore_https_errors=False,extra_http_headers={"Accept":"application/json"})
        try:
            login=await ctx.get("/login",max_redirects=0,max_retries=0)
            assert login.status==200
            f=Form()
            f.feed(await login.text())
            await login.dispose()
            assert f.csrf
            username=input("RAKURS username: ").strip()
            password=getpass.getpass("RAKURS password: ")
            code=getpass.getpass("MFA code (Enter if disabled): ").strip()
            try:
                r=await ctx.post("/login",form={"username":username,"password":password,"mfa_code":code,"csrf":f.csrf},
                                 max_redirects=0,max_retries=0)
            finally:
                del username,password,code
            emit("LOGIN_HTTP_STATUS",r.status)
            status=r.status
            await r.dispose()
            if status!=303:
                raise SystemExit("LOGIN_REVIEW_REQUIRED; no retry")
            snap=("/api/v1/parallel/snapshot",{"paired":"1"})
            day=datetime.strptime(DAY,"%Y-%m-%d").replace(tzinfo=ZoneInfo("Europe/Kyiv"))
            iso=lambda t:t.astimezone(timezone.utc).isoformat().replace("+00:00","Z")
            args={"date":DAY,"period":"day"}
            waves=[
              [("load","/api/v1/load/profile",{"day":DAY,"net":"1"}),
               ("battery","/api/v1/battery/analytics",{**args,"net":"1","compare":"1"}),
               ("inverter","/api/v1/parallel/inverter-analytics",{"date":DAY}),
               ("snapshot_1",*snap)],
              [("common_history","/api/v1/history/range",{"net":"1","key":"load_power","start":iso(day),"end":iso(day+timedelta(days=1))}),
               ("anomaly","/api/v1/parallel/anomalies",args),
               ("history","/api/v1/history",{"key":"pv_power","hours":"168","anchor":"latest","resolution":"auto","format":"compact-v1"}),
               ("snapshot_2",*snap)]
            ]
            results=[]
            async def call(name,path,params):
                t=monotonic()
                item={"name":name,"path":path}
                response=None
                try:
                    response=await ctx.get(path,params=params,max_redirects=0,max_retries=0)
                    item.update(status=response.status,server_timing=response.headers.get("server-timing"))
                    assert response.status==200,"non-200"
                    data=await response.json()
                    check(name,data)
                    item["result"]="PASS"
                except Exception as exc:
                    # Do not output raw exception strings, cookies or response bodies.
                    item.update(result="FAIL",error=type(exc).__name__)
                finally:
                    if response is not None:await response.dispose()
                item["elapsed_ms"]=round((monotonic()-t)*1000,2)
                emit("HTTP",item)
                return item
            baseline=memory()
            before=events()
            samples=[baseline]
            stop=asyncio.Event()
            async def monitor():
                while not stop.is_set():
                    samples.append(memory())
                    await asyncio.sleep(.2)
            task=asyncio.create_task(monitor())
            t=monotonic()
            try:
                results.append(await call("snapshot_baseline",*snap))
                for i,wave in enumerate(waves,1):
                    if any(r["result"]!="PASS" for r in results):break
                    emit("WAVE_START",{"wave":i,"concurrency":4})
                    results.extend(await asyncio.gather(*(call(*spec) for spec in wave)))
                    if max(samples)>=limit*.8:break
                await asyncio.sleep(1)
            finally:
                stop.set()
                await task
            after=events()
            delta={k:v-before.get(k,0) for k,v in after.items()}
            summary={"requests":len(results),"expected":9,"failures":sum(r["result"]!="PASS" for r in results),
                     "elapsed_seconds":round(monotonic()-t,3),"memory_baseline_mib":round(baseline/1048576,2),
                     "memory_sampled_peak_mib":round(max(samples)/1048576,2),"memory_final_mib":round(memory()/1048576,2),
                     "memory_limit_mib":round(limit/1048576,2),"memory_samples":len(samples),"memory_event_delta":delta}
            emit("CONCURRENT_SUMMARY",summary)
            passed=len(results)==9 and summary["failures"]==0 and max(samples)<limit*.8 and not any(delta.get(k,0) for k in ("oom","oom_kill","max"))
            print("V98_3_CONCURRENT_HTTP="+("PASS" if passed else "REVIEW_REQUIRED"),flush=True)
            if not passed:raise SystemExit(1)
        finally:
            await ctx.dispose()

if __name__=="__main__":
    asyncio.run(main())
