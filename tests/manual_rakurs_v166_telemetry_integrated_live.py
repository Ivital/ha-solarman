"""Single authenticated acceptance of new telemetry/analytics contracts, no hardware commands."""
from datetime import datetime,timezone,timedelta
from decimal import Decimal
from urllib.parse import urlencode
from manual_rakurs_v173_derived import BASE,check,emit,main

def get(page,path,params):
    response=page.context.request.get(BASE+"/api/v1"+path+"?"+urlencode(params),timeout=30000)
    check(response.status==200,path+" HTTP "+str(response.status))
    return response.json()

def stamp(s):return datetime.fromisoformat(s.replace("Z","+00:00"))

def accept(page,_):
    page.goto(BASE+"/#/grid")
    catalog=page.locator(".product-metric-catalog")
    catalog.wait_for(timeout=60000)
    rows=catalog.locator("[data-signal-key=grid_status], [data-signal-key=grid_power_factor]")
    check(rows.count()==2,"local Grid bit and PF in catalog")
    check(rows.evaluate_all("els=>els.every(e=>e.dataset.sourcePolicy==='reference_local'&&!!e.dataset.freshness)"),"local source and freshness DOM")
    # These reports may legitimately be absent; do not treat missing as zero.
    report=get(page,"/latest",{"device":"deye_inverter_1","keys":"grid_status,grid_power_factor"})["values"]
    for key,r in report.items():
        check(r["metadata_report"] is True and r["report_only"] is True,"metadata source")
        check(r["ingest_source"]=="rakurs_verified_decoder","decoder origin")
        if key=="grid_status":
            check(r["source_field"]=="p3_0149" and r["raw_value"] in ("Біт: 0","Біт: 1"),"Grid report")
            check(r["physical_state_verified"] is False,"Grid state claim")
        elif key=="grid_power_factor":
            check(r["source_field"]=="p3_0180" and -100<=Decimal(str(r["value_decimal"]))<=100,"PF report")
            check(r["physical_pf_verified"] is False,"PF physical claim")
    emit("GRID_METADATA",reported=sorted(report),missing=sorted({"grid_status","grid_power_factor"}-set(report)),physical_verified=False)
    # One requested date range per device; future and absent reports remain null.
    now=datetime.now(timezone.utc)
    start=now-timedelta(days=1)
    end=now+timedelta(days=2)
    for slot in (1,2):
        data=get(page,"/energy",{"device":"deye_inverter_"+str(slot),"period":"range",
            "start":start.isoformat(),"end":end.isoformat(),"daily_details":1})
        details=data["daily_details"]
        check(bool(details),"daily report")
        check(all(r["coverage_verified"] is False and r["source"]=="daily_counter_last_report" for r in details),"daily provenance")
        check(any(r["state"]=="future" for r in details),"future calendar day")
        for r in details:
            if r["state"]=="future":check(r["value"] is None and r["observed_at_utc"] is None,"future null")
            if r["value"] is not None:
                check(Decimal(str(r["value"]))>=0 and stamp(r["observed_at_utc"])<=datetime.now(timezone.utc),"daily actual report")
        emit("PV_DAILY",slot=slot,days=len(details),observed=sum(r["value"] is not None for r in details),
             future=sum(r["state"]=="future" for r in details),physical_verified=False)
    # GEN V1 data is optional, but an unsupported channel must not be fabricated.
    a="2026-12-11T10:00:00Z";b="2026-12-11T12:00:00Z"
    aligned=get(page,"/history/range",{"net":1,"method":"aligned-v1","grid":"utc5","key":"load_power","start":a,"end":b})
    check(aligned["aggregation_verified"] is False,"aligned provenance")
    if aligned.get("generator_history") is not None:
        check(aligned["generator_history"]=="verified_master_full_interval_v1" and aligned["generator_source"]=="master_only","GEN source contract")
    emit("GEN_ALIGNED",contract=aligned.get("generator_history"),buckets=len(aligned.get("buckets",[])),physical_verified=False)

if __name__=="__main__":
    main(accept)
    print("V166_TELEMETRY_INTEGRATED_LIVE=PASS G7=OPEN")
