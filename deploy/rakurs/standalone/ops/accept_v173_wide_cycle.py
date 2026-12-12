#!/usr/bin/env python3
"""V173 engineering evidence: exact completed paired wide cycle, read-only.

Uses the commissioned decoder's actual wire and causal identity checks.
Not an all-catalog coverage claim, not an independent physical calibration.
No equipment IO, no decoder checkpoint, no writes, no historical fallback.
"""
import argparse
import json
import re
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from time import monotonic

from standalone.paired_snapshot import (wide_cycle_report, compare_wide_binding as compare,
    DECODER,WIDE_REVIEW_UID as UID)

def report(m,cycle=None):
    return wide_cycle_report(m,cycle,budget_seconds=25)

def main():
    from standalone import app as m
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sha",required=True)
    ap.add_argument("--cycle",help="Exact recent completed v100p_*_04 UID")
    args=ap.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}",args.sha):
        ap.error("Expected full release SHA")
    if args.cycle and not UID.fullmatch(args.cycle):
        ap.error("Expected exact wide cycle completion UID")
    with m.app.app_context():
        result=report(m,args.cycle)
    fields=result.pop("fields",[])
    for item in fields:
        print("G7_FIELD",json.dumps(item,default=str,ensure_ascii=False))
    print("G7_CYCLE",json.dumps({"release_sha":args.sha,**result},default=str,ensure_ascii=False))
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("G7_WIDE_CYCLE_EVIDENCE="+result["state"])
    if result["state"]=="FAIL":
        raise SystemExit(1)


if __name__=="__main__":
    main()
