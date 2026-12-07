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
EXPECTED_READER_SHA256 = "2fa26feacf40dbfa04f8a39e166b89f8d1889b912bdeb12314dfbba05844dde6"
EXPECTED_TRANSPORT_SHA256 = "d5f0773b8fe8a801e5836393a6d3704a80115949a82814e7d1d490bcc25323ca"
ENV_KEYS = (
    "RAKURS_POLL_COMMISSIONED", "RAKURS_ALLOWED_GATEWAY_IPS",
    "RAKURS_INGEST_DB_USER", "RAKURS_INGEST_PASSWORD_FILE",
    "RAKURS_MYSQL_REQUIRE_TLS", "RAKURS_MYSQL_CA_FILE",
    "RAKURS_PERSISTENT_RTU_APPROVED",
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
    require(hashlib.sha256(Path(pw.__file__).read_bytes()).hexdigest()==EXPECTED_READER_SHA256,
            "Installed poller is not accepted V100.1a")
    require(hashlib.sha256(Path(pw.persistent_rtu.__file__).read_bytes()).hexdigest()==EXPECTED_TRANSPORT_SHA256,
            "Installed transport is not accepted V100.1a")
    require(os.environ.get("RAKURS_PERSISTENT_RTU_APPROVED")=="YES","Persistent mode not commissioned")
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


def no_local_client(pair, own_socket=None):
    require(systemctl("show",UNIT,"-p","MainPID","--value")=="0",
            "Poller process still running")
    require(systemctl("show",UNIT,"-p","ActiveState","--value")=="inactive",
            "Poller not inactive")
    endpoint = str(pair[0]["gateway_ip"])+":"+str(pair[0]["gateway_port"])
    own = None
    if own_socket is not None:
        local = own_socket.getsockname()
        remote = own_socket.getpeername()
        require(f"{remote[0]}:{remote[1]}"==endpoint,"Diagnostic socket endpoint mismatch")
        own = f"{local[0]}:{local[1]}"
    for line in subprocess.check_output(["ss","-Htn"],text=True,timeout=3).splitlines():
        parts=line.split()
        if len(parts)>=5 and parts[0]!="TIME-WAIT" and parts[4] in (
                endpoint,"[::ffff:"+str(pair[0]["gateway_ip"])+"]:"+str(pair[0]["gateway_port"])):
            if parts[0]=="ESTAB" and parts[3]==own:
                continue
            raise RuntimeError("Another local gateway TCP connection exists")


def benchmark(pw, pair):
    deadline = time.monotonic()+MAX_PROBE_SECONDS
    records=[]
    transport=pw.persistent_rtu
    transport.activate()
    def identity(items):
        keys=("id","device_key","gateway_ip","gateway_port","transport","slave_id","timeout_ms")
        return [tuple(d[k] for k in keys) for d in items]
    original=identity(pair)
    def measure(address,count,round_no):
        result=[]
        for d in pair:
            if time.monotonic()+int(d["timeout_ms"])/1000+0.5>deadline:
                emit("BUDGET_EXHAUSTED",{"address":address,"count":count})
                break
            fresh=devices(pw)
            require(identity(fresh)==original,"Commissioned device settings changed")
            no_local_client(pair,transport.collector_session.sock)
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
            sock=transport.collector_session.sock
            local_port=sock.getsockname()[1] if sock is not None else None
            row={"local_tcp_port":local_port,"round":round_no,"slave":int(d["slave_id"]),"address":address,
                 "count":count,"status":status,"error":error,"words":words,
                 "started_utc":started,"finished_utc":utc(),
                 "elapsed_ms":round((end-start)*1000,2)}
            emit("SPAN_READ",row)
            records.append(row)
            result.append((row,start,end))
            if status!="ok":
                break
            time.sleep(0.08)
        ok=len(result)==2 and all(r[0]["status"]=="ok" and r[0]["words"]==count for r in result)
        emit("SPAN_PAIR",{"round":round_no,"address":address,"count":count,
            "both_ok":ok,
            "start_skew_ms":round((result[1][1]-result[0][1])*1000,2) if len(result)==2 else None,
            "pair_duration_ms":round((result[-1][2]-result[0][1])*1000,2) if result else None})
        return ok
    require(measure(604,105,1),"Baseline failed; stop exploratory reads")
    wide=all(measure(587,122,n) for n in (1,2,3))
    # Fail closed on the first unsuccessful pair. No further exploratory
    # requests on a stream with an uncertain response or after an exception.
    limit=measure(584,125,1) if wide else None
    counters=measure(500,43,1) if limit else None
    compact=measure(514,22,1) if counters else None
    final_control=measure(604,105,2) if compact else None
    emit("BENCHMARK",{"122_three_rounds_pass":wide,"125_pair_pass":limit,
                       "43_counter_pair_pass":counters,"22_counter_pair_pass":compact,
                       "final_control_pass":final_control,
                       "distinct_successful_tcp_ports":sorted({r["local_tcp_port"] for r in records if r["status"]=="ok"}),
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
    try:
        benchmark(pw,pair)
    finally:
        pw.persistent_rtu.reset()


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
    require(env.get("RAKURS_PERSISTENT_RTU_APPROVED")=="YES","Accepted persistent poller required")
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
        time.sleep(5)
        run("probe",45)
    finally:
        # Restore the normal acquisition service on every normal error/exit.
        # Do not interrupt recovery with a second SIGINT/SIGTERM.
        signal.signal(signal.SIGINT,signal.SIG_IGN)
        signal.signal(signal.SIGTERM,signal.SIG_IGN)
        time.sleep(5)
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
