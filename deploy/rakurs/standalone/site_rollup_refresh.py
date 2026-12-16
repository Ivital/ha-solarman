"""Explicit V2 refresh under existing isolated rollup credentials.

Default is check-only. No timer, DDL, grants or physical archive writes.
"""
import argparse
from datetime import date,datetime,timedelta
import json
from .energy_period_rollup import ZONE
from .energy_rollup_refresh import READER,WRITER,invoke
from .site_rollup_store import prepare,MAX_BUNDLE_BYTES
from .site_history import ROLLUP_BUDGET_SECONDS

def refresh(first,last,*,apply=False,invoke_fn=invoke):
    if not first<=last<=first+timedelta(days=2) or last>datetime.now(ZONE).date():
        raise ValueError("One to three nonfuture calendar days")
    bundle=invoke_fn(READER,"standalone.site_rollup_store",
                    ["build","--from",first.isoformat(),"--through",last.isoformat()],timeout=max(70,(ROLLUP_BUDGET_SECONDS+10)*((last-first).days+1)))
    rows=prepare(bundle)
    expected=[first+timedelta(days=i) for i in range((last-first).days+1)]
    if [r[0] for r in rows]!=expected:raise ValueError("Unexpected bundle dates")
    result={"days":[str(r[0]) for r in rows],"check_only":not apply,"store":None,
            "coverage":{r["date"]:{k:v["coverage_pct"] for k,v in r["scenarios"].items()} for r in bundle["records"]}}
    if apply:
        raw=json.dumps(bundle,default=str,allow_nan=False).encode()
        if len(raw)>MAX_BUNDLE_BYTES:raise ValueError("Bundle limit")
        result["store"]=invoke_fn(WRITER,"standalone.site_rollup_store",["import","-"],payload=raw,timeout=20)
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--from",dest="first",type=date.fromisoformat)
    p.add_argument("--through",dest="last",type=date.fromisoformat)
    p.add_argument("--recent",action="store_true",help="Refresh yesterday and today in Kyiv time")
    p.add_argument("--apply",action="store_true")
    a=p.parse_args()
    if a.recent:
        if a.first is not None or a.last is not None:p.error("Choose recent or an explicit range")
        a.last=datetime.now(ZONE).date()
        a.first=a.last-timedelta(days=1)
    elif a.first is None or a.last is None:p.error("Provide both dates or --recent")
    print(json.dumps(refresh(a.first,a.last,apply=a.apply),default=str))

if __name__=="__main__":main()
