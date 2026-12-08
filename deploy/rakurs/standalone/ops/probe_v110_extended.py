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
SPANS = ((22,1),(10000,1),(20000,1))
EXPECTED_READER_BLOB = "775c53eba234a7f36718b21fd117fbacced8a123"
EXPECTED_TRANSPORT_BLOB = "d658ca5b95dd462b31a574e639fd75ae59175d70"
ENV_KEYS = (
    "RAKURS_POLL_COMMISSIONED", "RAKURS_ALLOWED_GATEWAY_IPS",
    "RAKURS_INGEST_DB_USER", "RAKURS_INGEST_PASSWORD_FILE",
    "RAKURS_MYSQL_REQUIRE_TLS", "RAKURS_MYSQL_CA_FILE",
    "RAKURS_PERSISTENT_RTU_APPROVED",
)
MAX_PROBE_SECONDS = 22


def emit(label, item):
    print(label, json.dumps(item, default=str, ensure_ascii=False), flush=True)


def systemctl(*args, timeout=15):
    return subprocess.check_output(["systemctl", *args], text=True, timeout=timeout).strip()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def utc():
    return datetime.now(timezone.utc).isoformat()


def blob_id(path):
    raw=Path(path).read_bytes()
    return hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\x00"+raw).hexdigest()


def load_reader():
    from standalone import poll_worker as pw
    require(Path(pw.__file__).resolve().is_relative_to(Path(ROOT)), "Wrong installed poller module")
    require(blob_id(pw.__file__)==EXPECTED_READER_BLOB,"Installed reader differs from accepted V109.1")
    require(blob_id(pw.persistent_rtu.__file__)==EXPECTED_TRANSPORT_BLOB,"Installed transport differs from accepted V109.1")
    require(os.environ.get("RAKURS_PERSISTENT_RTU_APPROVED")=="YES","Expected active persistent mode")
    require(not pw.persistent_rtu.enabled,"Isolated reader must not activate persistent mode")
    return pw


def self_test(pw):
    for address,count in SPANS:
        request=pw.make_read("rtu_tcp",1,3,address,count)
        require(len(request)==8 and request[1]==3,"Unexpected FC03 request")
        require(int.from_bytes(request[2:4],"big")==address,"Wrong address")
    try:
        pw.make_read("rtu_tcp",1,6,10000,1)
    except ValueError:
        pass
    else:
        raise RuntimeError("Write function accepted")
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


def benchmark(pw,pair):
    deadline=time.monotonic()+MAX_PROBE_SECONDS
    keys=("id","device_key","gateway_ip","gateway_port","transport","slave_id","timeout_ms","serial_number")
    def identity(items):return [tuple(d[k] for k in keys) for d in items]
    expected=identity(pair)
    results=[]
    for address,count in ((22,1),(10000,1),(20000,1),(22,1)):
        for d in pair:
            require(time.monotonic()+int(d["timeout_ms"])/1000+0.5<deadline,"Probe budget exhausted")
            require(identity(devices(pw))==expected,"Commissioned identity changed")
            no_local_client(pair)
            started=time.monotonic()
            payload=pw.poll_probe(dict(d,function_code=3,register_address=address,register_count=count))
            frame=payload["frames"][0]
            row={"slave":int(d["slave_id"]),"address":address,"count":count,"status":frame["status"],
                 "exception_code":frame["exception_code"],"error_code":frame["error_code"],
                 "words":frame["words"],"observed_at_utc":payload["observed_at_utc"],
                 "elapsed_ms":round((time.monotonic()-started)*1000,2)}
            emit("FC03_PROBE",row)
            results.append(row)
            if address==22:
                require(frame["status"]=="ok" and payload["quality"]=="good" and frame["words"]==[515],"Baseline identity word failed")
            elif frame["status"]=="ok":
                require(payload["quality"]=="good" and len(frame["words"])==count,"Invalid response")
            elif frame["status"]=="exception" and frame["exception_code"]==2:
                pass # Validated exception: only the requested address was rejected.
            else:
                raise RuntimeError("Uncertain response: stop all further diagnostic reads")
            time.sleep(.3)
    emit("PROBE_SUMMARY",{"requests":len(results),"extended_ok":sum(r["address"]>=10000 and r["status"]=="ok" for r in results),
         "extended_illegal_address":sum(r["address"]>=10000 and r["exception_code"]==2 for r in results),
         "database_writes_by_test":0})
    print("V110_EXTENDED_PROBE=COMPLETE",flush=True)


def child(mode):
    require(pwd.getpwuid(os.geteuid()).pw_name==ACCOUNT,"Wrong diagnostic user")
    pw=load_reader()
    if mode=="preflight":
        self_test(pw)
        emit("INSTALLED_READER_BLOB",blob_id(pw.__file__))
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
    require(os.getenv("RAKURS_EXCLUSIVE_GATEWAY_CONFIRMED")=="YES","Confirm no other gateway clients before executing")
    require(systemctl("show",UNIT,"-p","MainPID","--value")==str(pid),"Poller PID changed")
    started=time.monotonic()
    try:
        systemctl("stop",UNIT,timeout=20)
        print("NORMAL_POLLER_STOPPED",flush=True)
        time.sleep(5)
        run("probe",30)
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
