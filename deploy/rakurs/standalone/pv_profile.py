"""Administrator-provisioned PV engineering profile. Web access is read-only."""
import argparse
from datetime import datetime,timezone
import fcntl
import grp
import json
import math
import os
from pathlib import Path
import stat
import sys
import tempfile

CONFIG=Path("/etc/rakurs/pv-profile.json")
PHYSICAL={"tilt","azimuth","kwp","ac_limit_kw"}

def number(value,lo,hi):
    if type(value) not in (int,float) or not math.isfinite(value) or not lo<=value<=hi:
        raise ValueError("Invalid numeric PV profile parameter")
    return float(value)

def validate(raw):
    if not isinstance(raw,dict) or set(raw)!={"version","arrays","albedo","noct_c","gamma_per_c"} or type(raw["version"]) is not int or raw["version"]!=1:
        raise ValueError("Invalid PV profile schema")
    arrays=raw["arrays"]
    if not isinstance(arrays,list) or len(arrays)!=2 or any(not isinstance(a,dict) or type(a.get("slot")) is not int for a in arrays) or {a["slot"] for a in arrays}!={1,2}:
        raise ValueError("Exactly two PV slots required")
    result=[]
    for a in sorted(arrays,key=lambda a:a["slot"]):
        if set(a)!={"slot","tilt","azimuth","kwp","ac_limit_kw","performance_ratio","confirmed"}:
            raise ValueError("Invalid array fields")
        confirmed=a["confirmed"]
        if not isinstance(confirmed,list) or any(not isinstance(k,str) or k not in PHYSICAL for k in confirmed) or len(set(confirmed))!=len(confirmed):
            raise ValueError("Invalid confirmed fields")
        kwp=None if a["kwp"] is None else number(a["kwp"],.01,1000)
        cap=None if a["ac_limit_kw"] is None else number(a["ac_limit_kw"],.01,20)
        if (kwp is not None)!=("kwp" in confirmed) or (cap is not None)!=("ac_limit_kw" in confirmed) or (cap is not None and kwp is None):
            raise ValueError("DC capacity and AC cap must be explicitly confirmed or null; AC needs DC")
        result.append({"slot":a["slot"],"tilt":number(a["tilt"],0,180),"azimuth":number(a["azimuth"],0,360)%360,
                       "kwp":kwp,"ac_limit_kw":cap,"performance_ratio":number(a["performance_ratio"],.1,1),"confirmed":sorted(confirmed)})
    return {"version":1,"arrays":result,"albedo":number(raw["albedo"],0,1),
            "noct_c":number(raw["noct_c"],25,75),"gamma_per_c":number(raw["gamma_per_c"],-.02,0)}

def default_profile():
    # In-memory scenario only; never auto-publish this as hardware inventory.
    return {"version":1,"arrays":[{"slot":slot,"tilt":60.,"azimuth":220.,"kwp":None,"ac_limit_kw":None,
                                  "performance_ratio":.8,"confirmed":[]} for slot in (1,2)],
            "albedo":.2,"noct_c":45.,"gamma_per_c":-.0035}

def _load(path,validator):
    try:fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:return None
    with os.fdopen(fd,"r",encoding="utf-8") as stream:
        st=os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or stat.S_IMODE(st.st_mode)!=0o640 or st.st_size>8192:
            raise ValueError("Unsafe PV profile file")
        return validator(json.load(stream))


def load(path=None):
    return _load(path or CONFIG,validate)


def scenario_path():
    return CONFIG.with_name("pv-scenario.json")


def validate_scenario(raw):
    """Explicit estimates kept outside the physical profile and forecast gate."""
    if not isinstance(raw,dict) or set(raw)!={"version","arrays"} or type(raw["version"]) is not int or raw["version"]!=1:
        raise ValueError("Invalid scenario schema")
    arrays=raw["arrays"]
    if not isinstance(arrays,list) or len(arrays)!=2 or any(not isinstance(a,dict) or set(a)!={"slot","panel_count","module_wp"} or type(a["slot"]) is not int for a in arrays) or {a["slot"] for a in arrays}!={1,2}:
        raise ValueError("Exactly two scenario arrays required")
    result=[]
    for a in sorted(arrays,key=lambda a:a["slot"]):
        if type(a["panel_count"]) is not int or not 1<=a["panel_count"]<=10000:
            raise ValueError("Invalid panel count")
        wp=number(a["module_wp"],1,2000)
        number(a["panel_count"]*wp/1000,.01,1000)
        result.append({"slot":a["slot"],"panel_count":a["panel_count"],"module_wp":wp})
    return {"version":1,"arrays":result}


def load_scenario(path=None):
    return _load(path or scenario_path(),validate_scenario)

def parameters(profile):
    out={"albedo":profile["albedo"],"noct":profile["noct_c"],"gamma":profile["gamma_per_c"]}
    for a in profile["arrays"]:
        s=str(a["slot"])
        out.update({"tilt"+s:a["tilt"],"azimuth"+s:a["azimuth"],"kwp"+s:a["kwp"],
                    "pr"+s:a["performance_ratio"],"ac"+s:a["ac_limit_kw"]})
    return out

def public_profile():
    try:profile=load()
    except (OSError,ValueError,TypeError,KeyError):return {"state":"configuration_error"}
    result={"state":"configured" if profile is not None else "scenario_defaults",
            "profile":profile if profile is not None else default_profile(),
            "parameters":parameters(profile if profile is not None else default_profile())}
    try:
        scenario=load_scenario()
        if scenario is not None:
            result["scenario"]={"state":"estimated","arrays":[{**a,"kwp":a["panel_count"]*a["module_wp"]/1000} for a in scenario["arrays"]]}
    except (OSError,ValueError,TypeError,KeyError,OverflowError):
        result["scenario"]={"state":"configuration_error"}
    return result

def arguments(args):
    profile=load()
    if profile is None:return args
    # Explicit request values always override defaults, including empty DC/AC.
    values=parameters(profile)
    values.update(args)
    # Explicitly cleared DC must not inherit an AC cap.
    for slot in ("1","2"):
        if "kwp"+slot in args and args["kwp"+slot] in ("",None) and "ac"+slot not in args:
            values["ac"+slot]=None
    return values

def _publish(value,path,validator,loader):
    value=validator(value)
    if os.geteuid()!=0:raise PermissionError("Root required")
    directory=path.parent.lstat()
    if not stat.S_ISDIR(directory.st_mode) or directory.st_uid!=0 or directory.st_mode & 0o022:
        raise ValueError("Unsafe profile directory")
    fd=os.open(str(path)+".lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    with os.fdopen(fd,"a") as lock:
        st=os.fstat(lock.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode & 0o077:raise ValueError("Unsafe profile lock")
        fcntl.flock(lock,fcntl.LOCK_EX)
        existing=loader(path)
        if existing==value:return False
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,prefix=".pv-profile-",delete=False) as stream:
            tmp=Path(stream.name)
            try:
                json.dump(value,stream,ensure_ascii=False,indent=2,allow_nan=False)
                stream.write("\n");stream.flush()
                os.fchown(stream.fileno(),0,grp.getgrnam("rakurs").gr_gid)
                os.fchmod(stream.fileno(),0o640);os.fsync(stream.fileno())
            except BaseException:
                tmp.unlink(missing_ok=True);raise
        try:
            os.replace(tmp,path)
            fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
        finally:tmp.unlink(missing_ok=True)
    return True

def publish(value,path=None):
    return _publish(value,path or CONFIG,validate,load)


def publish_scenario(value,path=None):
    return _publish(value,path or scenario_path(),validate_scenario,load_scenario)


def main():
    parser=argparse.ArgumentParser(description="Validate or explicitly publish a PV engineering profile from stdin")
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check",action="store_true")
    mode.add_argument("--apply",action="store_true")
    mode.add_argument("--show",action="store_true")
    mode.add_argument("--scenario-check",action="store_true")
    mode.add_argument("--scenario-apply",action="store_true")
    args=parser.parse_args()
    if args.show:
        value=public_profile()
        print(json.dumps(value,indent=2,ensure_ascii=False))
        if value["state"]=="configuration_error":raise SystemExit(1)
        return
    raw=sys.stdin.read(8193)
    if len(raw)>8192:raise SystemExit("PV_PROFILE_TOO_LARGE")
    try:
        if args.scenario_check or args.scenario_apply:
            value=validate_scenario(json.loads(raw))
            if args.scenario_apply:print("PV_SCENARIO="+("UPDATED" if publish_scenario(value) else "UNCHANGED"))
            else:print("PV_SCENARIO_CHECK=PASS")
            print("MYSQL_WRITES=0 MODBUS_COMMANDS=0")
            return
        value=validate(json.loads(raw))
        if args.apply:
            print("PV_PROFILE="+("UPDATED" if publish(value) else "UNCHANGED"))
        else:print("PV_PROFILE_CHECK=PASS")
    except (OSError,ValueError,TypeError,KeyError):
        raise SystemExit("PV_PROFILE=REJECTED") from None
    print("MYSQL_WRITES=0 MODBUS_COMMANDS=0")

if __name__=="__main__":
    main()
