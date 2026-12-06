"""Live authenticated HTTPS test: two waves of four GETs, bounded pair observation.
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

def require(condition,label):
    if not condition:
        raise AssertionError(label)

def pair_details(d):
    p=d.get("paired_snapshot",{})
    if not isinstance(p,dict):return {"paired_state":"invalid_payload"}
    b=p.get("provisional_balance",{})
    return {"paired_state":p.get("state"),"batch_id":p.get("batch_id"),"wire_verified":p.get("wire_verified"),
            "balance_state":b.get("state") if isinstance(b,dict) else None,
            "balance_reason":b.get("reason") if isinstance(b,dict) else None,
            "device_count":len(d.get("devices",[])) if isinstance(d.get("devices"),list) else None,
            "span_seconds":p.get("span_seconds")}

def check(name,d):
    require(isinstance(d,dict),"response_object")
    if name.startswith("snapshot"):
        require(len(d["devices"])==2 and d["aggregation_verified"] is False,"snapshot_topology")
        p=d["paired_snapshot"]
        require(p["aggregation_verified"] is False and p["physical_loss_verified"] is False,"pair_provisional")
        state=p["state"]
        if state in ("incomplete_batch","unaligned_batch"):
            require(p["provisional_balance"]["state"]=="unavailable" and
                    p["provisional_balance"]["physical_verified"] is False and
                    "devices" not in p and not p.get("wire_verified"),"pair_fail_closed")
            return "TRANSIENT" if state=="incomplete_batch" else "PAIR_UNALIGNED"
        require(state=="available","pair_not_available")
        require(p["wire_verified"] is True and len(p["frame_ids"])==8 and
                len(set(p["frame_ids"]))==8 and len(p["devices"])==2,"pair_evidence")
        require(0<=float(p["span_seconds"])<=5 and
                all(0<=float(v)<=2 for v in p["pair_skew_seconds"].values()),"pair_alignment")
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
    return "PASS"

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
                    if name.startswith("snapshot") and isinstance(data,dict):
                        item.update(pair_details(data))
                    elif isinstance(data,dict):
                        item["data_state"]=data.get("state")
                        item["sample_state"]=data.get("sample_state")
                        item["common_energy_state"]=(data.get("common_energy_estimate") or {}).get("state")
                    item["result"]=check(name,data)
                except Exception as exc:
                    # Assertion labels are fixed by this test, not response bodies.
                    item.update(result="FAIL",error=type(exc).__name__)
                    if isinstance(exc,AssertionError):
                        item["check"]=str(exc)[:80] or "response_contract"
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
            observations=[]
            async def observe(label):
                # Each observation is preserved. Only an incomplete in-progress
                # batch can be observed again, never other integrity errors.
                for i in range(4):
                    if i:await asyncio.sleep(1.5)
                    item=await call(f"snapshot_{label}_{i+1}",*snap)
                    observations.append(item)
                    if item["result"]!="TRANSIENT":return item["result"]=="PASS"
                return False
            baseline_ready=False
            recovery_ready=None
            try:
                baseline_ready=await observe("baseline")
                for i,wave in enumerate(waves,1):
                    if any(r["result"]=="FAIL" for r in observations+results) or max(samples)>=limit*.8:break
                    emit("WAVE_START",{"wave":i,"concurrency":4})
                    results.extend(await asyncio.gather(*(call(*spec) for spec in wave)))
                if len(results)==8 and not any(r["result"]=="FAIL" for r in results) and max(samples)<limit*.8:
                    if not baseline_ready or any(r["result"] in ("TRANSIENT","PAIR_UNALIGNED") for r in results):
                        recovery_ready=await observe("recovery")
                await asyncio.sleep(1)
            finally:
                stop.set()
                await task
            after=events()
            delta={k:v-before.get(k,0) for k,v in after.items()}
            summary={"wave_requests":len(results),"expected_wave_requests":8,"wave_failures":sum(r["result"]=="FAIL" for r in results),
                     "wave_transient_pairs":sum(r["result"]=="TRANSIENT" for r in results),
                     "unaligned_pairs":sum(r["result"]=="PAIR_UNALIGNED" for r in observations+results),
                     "pair_observations":len(observations),"baseline_pair_available":baseline_ready,
                     "recovery_pair_available":recovery_ready,
                     "all_pair_states":[{"name":r["name"],"state":r.get("paired_state"),"result":r["result"]} for r in observations+results if r["name"].startswith("snapshot")],
                     "elapsed_seconds":round(monotonic()-t,3),"memory_baseline_mib":round(baseline/1048576,2),
                     "memory_sampled_peak_mib":round(max(samples)/1048576,2),"memory_final_mib":round(memory()/1048576,2),
                     "memory_limit_mib":round(limit/1048576,2),"memory_samples":len(samples),"memory_event_delta":delta}
            emit("CONCURRENT_SUMMARY",summary)
            performance_ok=len(results)==8 and summary["wave_failures"]==0 and max(samples)<limit*.8 and not any(delta.get(k,0) for k in ("oom","oom_kill","max"))
            pair_ok=baseline_ready and summary["unaligned_pairs"]==0 and (summary["wave_transient_pairs"]==0 or recovery_ready is True) and not any(r["result"]=="FAIL" for r in observations)
            print("V98_3_CONCURRENT_HTTP="+("PASS" if performance_ok else "REVIEW_REQUIRED"),flush=True)
            print("V98_3_PAIR_AVAILABILITY="+("AVAILABLE_WITH_TRANSIENT" if pair_ok and any(r["result"]=="TRANSIENT" for r in observations+results) else "PASS" if pair_ok else "REVIEW_REQUIRED"),flush=True)
            if not performance_ok or not pair_ok:raise SystemExit(1)
        finally:
            await ctx.dispose()

def self_test():
    p={"aggregation_verified":False,"physical_loss_verified":False,
       "state":"incomplete_batch","provisional_balance":{"state":"unavailable","physical_verified":False}}
    d={"devices":[{},{}],"aggregation_verified":False,"paired_snapshot":p}
    assert check("snapshot_test",d)=="TRANSIENT"
    assert check("snapshot_test",dict(d,paired_snapshot=dict(p,state="unaligned_batch")))=="PAIR_UNALIGNED"
    for invalid in (dict(p,state="wire_verification_failed"),dict(p,wire_verified=True),dict(p,state="no_fresh_batch")):
        try:check("snapshot_test",dict(d,paired_snapshot=invalid))
        except AssertionError:pass
        else:raise AssertionError("Invalid pair accepted")
    good=dict(p,state="available",wire_verified=True,frame_ids=list(range(8)),devices=[{},{}],
              span_seconds=3,pair_skew_seconds={"battery":0.3,"bms":0.4,"ac":0.5,"load":0.6})
    assert check("snapshot_test",dict(d,paired_snapshot=good))=="PASS"
    print("PAIR_CONTRACT_FIXTURE=PASS",flush=True)

if __name__=="__main__":
    if sys.argv[1:]==["--self-test"]:self_test()
    else:asyncio.run(main())
