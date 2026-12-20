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
    return {"version":1,"arrays":[{"slot":slot,"tilt":51. if slot==1 else 95.,"azimuth":198. if slot==1 else 108.,"kwp":None,"ac_limit_kw":None,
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

def topology_path():
    return CONFIG.with_name("pv-topology.json")


def validate_topology(raw):
    """Physical inventory is independent of the legacy two-plane PV profile."""
    if not isinstance(raw,dict) or set(raw)!={"version","module","trackers","planes","orientation_state"} or type(raw["version"]) is not int or raw["version"]!=1:
        raise ValueError("Invalid PV topology schema")
    module=raw["module"]
    if not isinstance(module,dict) or set(module)!={"model","wp","vmpp_v","voc_v","impp_a","isc_a","gamma_per_c","voc_per_c"}:
        raise ValueError("Invalid module passport")
    model=module["model"]
    if not isinstance(model,str) or not 1<=len(model)<=100 or any(ord(c)<32 for c in model):
        raise ValueError("Invalid module model")
    m={"model":model}
    for k,lo,hi in (("wp",1,2000),("vmpp_v",1,200),("voc_v",1,200),("impp_a",.01,100),("isc_a",.01,100),("gamma_per_c",-.02,0),("voc_per_c",-.02,0)):
        m[k]=number(module[k],lo,hi)
    if m["voc_v"]<=m["vmpp_v"] or m["isc_a"]<m["impp_a"] or abs(m["wp"]-m["vmpp_v"]*m["impp_a"])>m["wp"]*.05:
        raise ValueError("Inconsistent module passport")
    state=raw["orientation_state"]
    if state not in ("provisional","confirmed"):
        raise ValueError("Orientation evidence state required")
    planes=raw["planes"]
    if not isinstance(planes,list) or len(planes)!=2 or any(not isinstance(p,dict) or set(p)!={"plane","tilt","azimuth"} or type(p["plane"]) is not int for p in planes) or {p["plane"] for p in planes}!={1,2}:
        raise ValueError("Exactly two geometric planes required")
    planes=[{"plane":p["plane"],"tilt":number(p["tilt"],0,180),"azimuth":number(p["azimuth"],0,360)%360} for p in sorted(planes,key=lambda p:p["plane"])]
    trackers=raw["trackers"]
    if not isinstance(trackers,list) or len(trackers)!=4:
        raise ValueError("Exactly four tracker records required")
    seen=set()
    result=[]
    for t in trackers:
        if not isinstance(t,dict) or set(t)!={"slot","mppt","strings","panels_per_string","plane"}:
            raise ValueError("Invalid tracker record")
        s,k,n,p,g=(t[x] for x in ("slot","mppt","strings","panels_per_string","plane"))
        if any(type(v) is not int for v in (s,k,n,p)) or s not in (1,2) or k not in (1,2) or (s,k) in seen or not 0<=n<=2:
            raise ValueError("Invalid tracker identity or string count")
        if n==0:
            if p!=0 or g is not None:raise ValueError("Inactive tracker must have zero panels and no plane")
        elif not 1<=p<=100 or type(g) is not int or g not in (1,2):
            raise ValueError("Active tracker requires string length and plane")
        seen.add((s,k))
        result.append(dict(t))
    if not any(t["strings"] for t in result) or {t["plane"] for t in result if t["strings"]}!={1,2}:
        raise ValueError("Both modeled planes require active trackers")
    return {"version":1,"module":m,"orientation_state":state,"planes":planes,"trackers":sorted(result,key=lambda t:(t["slot"],t["mppt"]))}


def load_topology(path=None):
    return _load(path or topology_path(),validate_topology)


def topology_summary(raw):
    value=validate_topology(raw)
    m=value["module"]
    trackers=[]
    for t in value["trackers"]:
        n,p=t["strings"],t["panels_per_string"]
        trackers.append({**t,"panels":n*p,"kwp":round(n*p*m["wp"]/1000,6),
                         "vmpp_v":round(p*m["vmpp_v"],3),"voc_v":round(p*m["voc_v"],3),
                         "impp_a":round(n*m["impp_a"],3),"isc_a":round(n*m["isc_a"],3)})
    def group(key,k):
        members=[t for t in trackers if t[key]==k]
        return {"panels":sum(t["panels"] for t in members),"strings":sum(t["strings"] for t in members),
                "kwp":round(sum(t["kwp"] for t in members),6)}
    inverters=[{"slot":s,**group("slot",s)} for s in (1,2)]
    planes=[{**p,**group("plane",p["plane"]),"trackers":[{"slot":t["slot"],"mppt":t["mppt"]} for t in trackers if t["plane"]==p["plane"]]} for p in value["planes"]]
    physical_strings=[{"id":f"d{t['slot']}-mppt{t['mppt']}-s{n}","slot":t["slot"],"mppt":t["mppt"],"number":n,
                       "plane":t["plane"],"panels":t["panels_per_string"],"kwp":round(t["panels_per_string"]*m["wp"]/1000,6),
                       "telemetry_scope":"mppt_aggregate"}
                      for t in trackers for n in range(1,t["strings"]+1)]
    return {"state":"configured","module":m,"orientation_state":value["orientation_state"],"trackers":trackers,"physical_strings":physical_strings,
            "inverters":inverters,"planes":planes,"total_panels":sum(t["panels"] for t in trackers),
            "total_strings":sum(t["strings"] for t in trackers),"total_kwp":round(sum(t["kwp"] for t in trackers),6)}


def geometry_scenario(topology,profile):
    """Explicit scenario only: plane IDs must not be interpreted as inverter slots."""
    summary=topology_summary(topology)
    values={"albedo":profile["albedo"],"noct":profile["noct_c"],"gamma":summary["module"]["gamma_per_c"]}
    for p in summary["planes"]:
        s=str(p["plane"])
        values.update({"tilt"+s:p["tilt"],"azimuth"+s:p["azimuth"],"kwp"+s:p["kwp"],"pr"+s:profile["arrays"][p["plane"]-1]["performance_ratio"],"ac"+s:None})
    return {"state":"estimated","basis":"geometry_plane","orientation_state":summary["orientation_state"],
            "planes":summary["planes"],"parameters":values}


def inverter_potential(topology,params,potential):
    """Map independent plane-specific yield to physical MPPT capacities, then inverters.

    A comparison against actual inverter counters must use installed capacities.
    Explicit edited geometry/PR/thermal parameters remain scenarios, not inventory.
    Plane-level AC clipping cannot be physically attributed to mixed inverters.
    """
    summary=topology_summary(topology)
    planes={a["slot"]:a for a in params["arrays"]}
    for p in summary["planes"]:
        a=planes[p["plane"]]
        if a["kwp"] is None or abs(a["kwp"]-p["kwp"])>1e-6:
            raise ValueError("Physical comparison requires installed plane capacities")
        if a.get("ac_kw") is not None:
            raise ValueError("Plane AC cap is not an inverter AC cap")
    mapped={}
    for stamp,values in potential.items():
        hourly={}
        for inv in summary["inverters"]:
            slot=inv["slot"]
            trackers=[t for t in summary["trackers"] if t["slot"]==slot and t["strings"]]
            if not trackers or any(t["plane"] not in values for t in trackers):
                continue
            kwp=inv["kwp"]
            if kwp<=0:continue
            poa=sum(values[t["plane"]]["poa_wh_m2"]*t["kwp"] for t in trackers)/kwp
            energy=sum(values[t["plane"]]["specific_kwh_kwp"]*t["kwp"] for t in trackers)
            hourly[slot]={"poa_wh_m2":poa,"specific_kwh_kwp":energy/kwp,"scenario_kwh":energy}
        mapped[stamp]=hourly
    physical={**params,"arrays":[{"slot":i["slot"],"kwp":i["kwp"]} for i in summary["inverters"]],
              "basis":"physical_inverter","geometry_arrays":params["arrays"],
              "orientation_state":summary["orientation_state"],"trackers":summary["trackers"]}
    return physical,mapped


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
    try:
        topology=load_topology()
        if topology is not None:
            result["topology"]=topology_summary(topology)
            result["geometry_scenario"]=geometry_scenario(topology,result["profile"])
            old=result.get("scenario",{}).get("arrays",[])
            if old:
                expected=[p["panels"]*result["topology"]["module"]["wp"]/1000 for p in result["topology"]["planes"]]
                result["legacy_scenario_conflict"]=any(abs(a["kwp"]-v)>1e-6 for a,v in zip(old,expected))
    except (OSError,ValueError,TypeError,KeyError,OverflowError):
        result["topology"]={"state":"configuration_error"}
    return result

def arguments(args):
    profile=load()
    if profile is None:return args
    # The explicit geometry-plane request uses installed topology, not
    # legacy slot capacities. Legacy callers retain their original contract.
    if args.get("basis")=="geometry_plane":
        topology=load_topology()
        if topology is None:raise ValueError("Physical PV topology required")
        values=geometry_scenario(topology,profile)["parameters"]
        values["thermal"]="1"
    else:
        values=parameters(profile)
    # Explicit edits remain scenarios, including intentionally empty DC/AC.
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


def publish_topology(value,path=None):
    return _publish(value,path or topology_path(),validate_topology,load_topology)


def main():
    parser=argparse.ArgumentParser(description="Validate or explicitly publish a PV engineering profile from stdin")
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check",action="store_true")
    mode.add_argument("--apply",action="store_true")
    mode.add_argument("--show",action="store_true")
    mode.add_argument("--scenario-check",action="store_true")
    mode.add_argument("--scenario-apply",action="store_true")
    mode.add_argument("--topology-check",action="store_true")
    mode.add_argument("--topology-apply",action="store_true")
    args=parser.parse_args()
    if args.show:
        value=public_profile()
        print(json.dumps(value,indent=2,ensure_ascii=False))
        if value["state"]=="configuration_error":raise SystemExit(1)
        return
    raw=sys.stdin.read(8193)
    if len(raw)>8192:raise SystemExit("PV_PROFILE_TOO_LARGE")
    try:
        if args.topology_check or args.topology_apply:
            value=validate_topology(json.loads(raw))
            if args.topology_apply:print("PV_TOPOLOGY="+("UPDATED" if publish_topology(value) else "UNCHANGED"))
            else:print("PV_TOPOLOGY_CHECK=PASS")
            print(json.dumps(topology_summary(value),ensure_ascii=False,sort_keys=True))
            print("MYSQL_WRITES=0 MODBUS_COMMANDS=0")
            return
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
