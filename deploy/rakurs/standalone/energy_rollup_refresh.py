"""Bounded refresh of derived daily rollups with distinct MySQL credentials.

Run only under the isolated rakurs-rollup OS account. Reader and writer
subprocesses receive their respective credential paths, never the web secret.
A missing day is not a zero and does not replace a previously stored estimate.
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import date,datetime,timedelta
from pathlib import Path

from .energy_period_rollup import SCHEMA,ZONE
from .energy_rollup_store import prepare,MAX_BUNDLE_BYTES

READER="rakurs_rollup_reader"
WRITER="rakurs_rollup_writer"
CONFIG=Path("/etc/rakurs-rollup")


def environment(account):
    if account not in (READER,WRITER):
        raise ValueError("Unexpected rollup account")
    env=dict(os.environ)
    for key in ("RAKURS_DB_USER","RAKURS_DB_PASSWORD_FILE","RAKURS_SESSION_SECRET_FILE"):
        env.pop(key,None)
    env.update(RAKURS_DB_USER=account,
               RAKURS_DB_PASSWORD_FILE=str(CONFIG/("reader_password" if account==READER else "mysql_password")),
               RAKURS_MYSQL_REQUIRE_TLS="1",RAKURS_MYSQL_CA_FILE=str(CONFIG/"mysql-ca.pem"),
               PYTHONNOUSERSITE="1",PYTHONDONTWRITEBYTECODE="1")
    return env


def invoke(account,module,args,*,payload=None,timeout=35):
    result=subprocess.run([sys.executable,"-B","-S","-m",module,*args],
                          input=payload,stdout=subprocess.PIPE,check=True,
                          env=environment(account),timeout=timeout)
    if len(result.stdout)>MAX_BUNDLE_BYTES:
        raise ValueError("Oversized subprocess response")
    return json.loads(result.stdout)


def refresh(first,last,*,check_only=False,invoke_fn=invoke):
    if not first<=last<=first+timedelta(days=2):
        raise ValueError("Refresh limited to three consecutive calendar days")
    bundle=invoke_fn(READER,"standalone.energy_period_rollup",
                    ["build","--from",first.isoformat(),"--through",last.isoformat()],timeout=42)
    if bundle.get("schema")!=SCHEMA:
        raise ValueError("Unsupported daily bundle")
    rows=bundle["records"]
    expected=[(first+timedelta(days=i)).isoformat() for i in range((last-first).days+1)]
    if [r["date"] for r in rows]!=expected:
        raise ValueError("Unexpected daily bundle dates")
    accepted=[r for r in rows if r["report"].get("state")=="estimated"]
    missing=[r["date"] for r in rows if r["report"].get("state")!="estimated"]
    report={"as_of":bundle["as_of"],"requested_days":expected,
            "estimated_days":[r["date"] for r in accepted],"unavailable_days":missing,
            "check_only":check_only,"store":None}
    if not accepted:
        report["state"]="unavailable"
        return report
    selected={**bundle,"records":accepted}
    prepare(selected)
    if not check_only:
        raw=json.dumps(selected,allow_nan=False).encode()
        if len(raw)>MAX_BUNDLE_BYTES:
            raise ValueError("Oversized daily bundle")
        report["store"]=invoke_fn(WRITER,"standalone.energy_rollup_store",
                                  ["import","-"],payload=raw,timeout=20)
    report["state"]="partial" if missing else "available"
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from",dest="first",type=date.fromisoformat)
    parser.add_argument("--through",dest="last",type=date.fromisoformat)
    parser.add_argument("--check",action="store_true")
    args=parser.parse_args()
    if (args.first is None)!=(args.last is None):
        parser.error("Provide both --from and --through")
    today=datetime.now(ZONE).date()
    first=args.first if args.first is not None else today-timedelta(days=2)
    last=args.last if args.last is not None else today
    if last>today:
        parser.error("Future date")
    result=refresh(first,last,check_only=args.check)
    print(json.dumps(result,ensure_ascii=False))
    if result["state"]=="unavailable":
        raise SystemExit(2)


if __name__=="__main__":
    main()
