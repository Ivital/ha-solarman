#!/usr/bin/env python3
"""V100 commissioning-only FC03 span benchmark; no production installation.

Root supervisor runs the installed poller's wire reader as rakurs-poller.
Preflight uses SELECTs only. A bounded maintenance window prevents a second
local poller. Diagnostic samples are deliberately NOT ingested as telemetry.
A remote client on the gateway cannot be excluded by a local socket check.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone

UNIT = "rakurs-poller.service"
ROOT = "/opt/rakurs-poller"
ACCOUNT = "rakurs-poller"
SPANS = ((604,105),(587,122),(584,125),(500,43),(514,22))
ENV_KEYS = (
    "RAKURS_POLL_COMMISSIONED", "RAKURS_ALLOWED_GATEWAY_IPS",
    "RAKURS_INGEST_DB_USER", "RAKURS_INGEST_PASSWORD_FILE",
    "RAKURS_MYSQL_REQUIRE_TLS", "RAKURS_MYSQL_CA_FILE",
)
MAX_PROBE_SECONDS = 35


def emit(label, item):
    print(label, json.dumps(item, default=str, ensure_ascii=False), flush=True)


def systemctl(*args, timeout=15):
    return subprocess.check_output(["systemctl", *args], text=True, timeout=timeout).strip()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def utc():
    return datetime.now(timezone.utc).isoformat()


def load_reader():
    from standalone import poll_worker as pw
    require(Path(pw.__file__).resolve().is_relative_to(Path(ROOT)), "Wrong installed poller module")
    require({(650,10),(604,105)} <= set(pw.POWER_SNAPSHOT_SPANS), "Unknown reader allowlist")
    # Extend the exact allowlist in this isolated diagnostic process only.
    pw.POWER_SNAPSHOT_SPANS = frozenset(set(pw.POWER_SNAPSHOT_SPANS) | set(SPANS))
    return pw


def self_test(pw):
    from standalone.modbus_wire import verify_read
    import struct
    for address, count in SPANS:
        request = pw.make_read("rtu_tcp",1,3,address,count,power_snapshot=True)
        require(len(request)==8, "Invalid request size")
        words = list(range(count))
        body = bytes((1,3,count*2)) + struct.pack(">"+"H"*count,*words)
        response = body + pw.crc16(body).to_bytes(2,"little")
        verify_read(transport="gateway",wire_format="rtu",slave=1,fc=3,
                    address=address,count=count,status="ok",request=request,
                    response=response,words=words,bits=[],exception_code=None)
    for fc, address, count in ((6,604,105),(3,584,126),(3,0,125)):
        try:
            pw.make_read("rtu_tcp",1,fc,address,count,power_snapshot=True)
        except ValueError:
            continue
        raise RuntimeError("Unsafe request accepted")
    emit("WIRE_FIXTURES","PASS")


def devices(pw):
    require(os.environ.get("RAKURS_POLL_COMMISSIONED")=="YES","Not commissioned")
    db = pw.connect()
    try:
        with db.cursor() as cur:
            cur.execute("START TRANSACTION READ ONLY")
            cur.execute("SELECT enabled,interval_seconds FROM rakurs_poll_settings WHERE id=1")
            cfg = cur.fetchone()
            cur.execute("SELECT state FROM rakurs_poll_manual WHERE id=1")
            manual = cur.fetchone()
        require(cfg and cfg["enabled"]==1,"Polling disabled")
        require(not manual or manual["state"] not in ("queued","running"),"Manual poll pending")
        pair = sorted(pw.ready_devices(db),key=lambda d:int(d["slave_id"]))
        require(len(pair)==2 and [int(d["slave_id"]) for d in pair]==[1,2],"Verified pair unavailable")
        require([int(d["id"]) for d in pair]==[1,2],"Unexpected device IDs")
        require(len({(d["gateway_ip"],int(d["gateway_port"]),d["transport"]) for d in pair})==1,
                "Different gateways")
        require(all(d["transport"]=="rtu_tcp" and 200<=int(d["timeout_ms"])<=2500 for d in pair),
                "Unexpected transport or timeout")
        emit("CONFIG",{"interval_seconds":cfg["interval_seconds"],
                       "slaves":[int(d["slave_id"]) for d in pair],
                       "timeouts_ms":[int(d["timeout_ms"]) for d in pair]})
        return pair
    finally:
        db.rollback()
        db.close()


def no_local_client(pair):
    require(systemctl("show",UNIT,"-p","MainPID","--value")=="0",
            "Poller process still running")
    require(systemctl("show",UNIT,"-p","ActiveState","--value")=="inactive",
            "Poller not inactive")
    endpoint = str(pair[0]["gateway_ip"])+":"+str(pair[0]["gateway_port"])
    for line in subprocess.check_output(["ss","-Htn"],text=True,timeout=3).splitlines():
        parts=line.split()
        if len(parts)>=5 and parts[0]!="TIME-WAIT" and parts[4] in (
                endpoint,"[::ffff:"+str(pair[0]["gateway_ip"])+"]:"+str(pair[0]["gateway_port"])):
            raise RuntimeError("Another local gateway TCP connection exists")


def benchmark(pw, pair):
    deadline = time.monotonic()+MAX_PROBE_SECONDS
    records=[]
    def measure(address,count,round_no):
        result=[]
        for d in pair:
            if time.monotonic()+int(d["timeout_ms"])/1000+0.5>deadline:
                emit("BUDGET_EXHAUSTED",{"address":address,"count":count})
                break
            no_local_client(pair)
            start=time.monotonic()
            started=utc()
            status="error"
            error=None
            words=0
            try:
                payload=pw.poll_probe(dict(d,function_code=3,register_address=address,
                                            register_count=count,power_snapshot=True))
                frame=payload["frames"][0]
                status=frame["status"]
                words=len(frame.get("words") or [])
                error=frame.get("error_code") or frame.get("exception_code")
                if status=="ok":
                    require(payload["quality"]=="good" and words==count
                            and frame["start_address"]==address
                            and frame["requested_count"]==count
                            and payload["slave_id"]==d["slave_id"],"Reply metadata mismatch")
            except Exception as exc:
                status="rejected"
                error=type(exc).__name__
            end=time.monotonic()
            row={"round":round_no,"slave":int(d["slave_id"]),"address":address,
                 "count":count,"status":status,"error":error,"words":words,
                 "started_utc":started,"finished_utc":utc(),
                 "elapsed_ms":round((end-start)*1000,2)}
            emit("SPAN_READ",row)
            records.append(row)
            result.append((row,start,end))
            time.sleep(0.08)
        ok=len(result)==2 and all(r[0]["status"]=="ok" and r[0]["words"]==count for r in result)
        emit("SPAN_PAIR",{"round":round_no,"address":address,"count":count,
            "both_ok":ok,
            "start_skew_ms":round((result[1][1]-result[0][1])*1000,2) if len(result)==2 else None,
            "pair_duration_ms":round((result[-1][2]-result[0][1])*1000,2) if result else None})
        return ok
    require(measure(604,105,1),"Baseline failed; stop exploratory reads")
    wide=measure(587,122,1)
    if wide:
        wide=measure(587,122,2)
    limit=measure(584,125,1)
    counters=measure(500,43,1)
    fallback=None if counters else measure(514,22,1)
    emit("BENCHMARK",{"122_two_rounds_pass":wide,"125_pair_pass":limit,
                       "43_counter_pair_pass":counters,"22_counter_pair_pass":fallback,
                       "requests":len(records),"ok":sum(r["status"]=="ok" for r in records),
                       "database_writes_by_test":0})
    print("V100_SPAN_BENCHMARK=COMPLETE",flush=True)


def child(mode):
    require(pwd.getpwuid(os.geteuid()).pw_name==ACCOUNT,"Wrong diagnostic user")
    pw=load_reader()
    if mode=="preflight":
        self_test(pw)
        emit("INSTALLED_READER_SHA256",hashlib.sha256(Path(pw.__file__).read_bytes()).hexdigest())
        devices(pw)
        print("PREFLIGHT=PASS",flush=True)
        return
    pair=devices(pw)
    no_local_client(pair)
    benchmark(pw,pair)


def supervisor(execute):
    require(os.geteuid()==0,"Supervisor must run as root")
    require(systemctl("show",UNIT,"-p","User","--value")==ACCOUNT,"Wrong service user")
    require(systemctl("show",UNIT,"-p","WorkingDirectory","--value")==ROOT,"Wrong service directory")
    require(systemctl("is-active",UNIT)=="active","Poller not active")
    pid=int(systemctl("show",UNIT,"-p","MainPID","--value"))
    require(pid>0,"Missing active PID")
    proc=Path("/proc")/str(pid)
    entries=proc.joinpath("environ").read_bytes().split(b"\0")
    env=dict(x.decode().split("=",1) for x in entries if b"=" in x)
    argv=proc.joinpath("cmdline").read_bytes().split(b"\0")
    executable=os.fsdecode(argv[0])
    require(os.path.isabs(executable) and Path(executable).is_file(),"Unexpected Python executable")
    require(env.get("PYTHONPATH")==ROOT,"Unexpected active Python path")
    account=pwd.getpwnam(ACCOUNT)
    child_env={"PATH":"/usr/bin:/bin","PYTHONPATH":ROOT,"PYTHONNOUSERSITE":"1",
               "PYTHONDONTWRITEBYTECODE":"1","HOME":account.pw_dir}
    child_env.update({k:env[k] for k in ENV_KEYS if k in env})
    script=str(Path(__file__).resolve())
    def run(mode,timeout):
        subprocess.run([executable,"-B","-P",script,"--"+mode],cwd=ROOT,env=child_env,
                       user=account.pw_uid,group=account.pw_gid,
                       extra_groups=os.getgrouplist(ACCOUNT,account.pw_gid),
                       timeout=timeout,check=True)
    run("preflight",20)
    if not execute:
        return
    require(systemctl("show",UNIT,"-p","MainPID","--value")==str(pid),"Poller PID changed")
    started=time.monotonic()
    try:
        systemctl("stop",UNIT,timeout=20)
        print("NORMAL_POLLER_STOPPED",flush=True)
        run("probe",45)
    finally:
        # Restore the normal acquisition service on every normal error/exit.
        # Do not interrupt recovery with a second SIGINT/SIGTERM.
        signal.signal(signal.SIGINT,signal.SIG_IGN)
        signal.signal(signal.SIGTERM,signal.SIG_IGN)
        systemctl("start",UNIT,timeout=25)
        require(systemctl("is-active",UNIT)=="active","Poller failed to restart")
        emit("POLLER_RESTORED",{"pid":systemctl("show",UNIT,"-p","MainPID","--value"),
                                "maintenance_seconds":round(time.monotonic()-started,2)})


def interrupted(signum, frame):
    raise KeyboardInterrupt("Interrupted; restore poller")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_mutually_exclusive_group(required=True)
    for mode in ("check","execute","preflight","probe"):
        modes.add_argument("--"+mode,action="store_true")
    args=parser.parse_args()
    signal.signal(signal.SIGTERM,interrupted)
    if args.preflight or args.probe:
        child("preflight" if args.preflight else "probe")
    else:
        supervisor(args.execute)
