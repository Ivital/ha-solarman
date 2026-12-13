"""Read-only periodic RAKURS operational monitoring.
Only diagnostic episode metadata is persisted in the systemd StateDirectory.
No Modbus connection, no MySQL writes, no external notification channel.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
import json
import math
import os
import re
import stat
import tempfile

STATE=Path("/var/lib/rakurs-alerts/state.json")
CONFIG=Path("/etc/rakurs/alert_rules.json")
KEY=re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MAX_RULES=24
MAX_EVENTS=200

def utc_now():
    return datetime.now(timezone.utc)

def parse_time(value):
    if isinstance(value,str):
        value=datetime.fromisoformat(value.replace("Z","+00:00"))
    if not isinstance(value,datetime):
        raise ValueError("Invalid timestamp")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

def iso(value):
    return parse_time(value).isoformat().replace("+00:00","Z")

def decimal(value):
    if value is None or isinstance(value,bool):
        raise ValueError("Missing number")
    try:
        n=Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Invalid number") from exc
    if not n.is_finite() or abs(n)>Decimal("1000000000"):
        raise ValueError("Invalid number")
    return n

def rules_from_config(value):
    if not isinstance(value,dict) or not isinstance(value.get("rules",[]),list):
        raise ValueError("Invalid alarm rules")
    rules=value.get("rules",[])
    if len(rules)>MAX_RULES:
        raise ValueError("Too many rules")
    result={}
    for rule in rules:
        if not isinstance(rule,dict):
            raise ValueError("Invalid rule")
        key=rule.get("id")
        signal=rule.get("signal")
        if not isinstance(key,str) or not KEY.fullmatch(key) or key in result or not isinstance(signal,str) or not KEY.fullmatch(signal):
            raise ValueError("Invalid or duplicate rule identifier")
        unit=rule.get("unit")
        if not isinstance(unit,str) or not unit or len(unit)>32 or type(rule.get("slot")) is not int or rule["slot"] not in (1,2):
            raise ValueError("Invalid rule device or unit")
        direction=rule.get("direction")
        if direction not in ("above","below"):
            raise ValueError("Invalid direction")
        threshold,hysteresis=decimal(rule.get("threshold")),decimal(rule.get("hysteresis"))
        delay,gap=rule.get("delay_seconds"),rule.get("max_gap_seconds")
        if hysteresis<0 or type(delay) is not int or type(gap) is not int or not 0<=delay<=86400 or not 60<=gap<=86400:
            raise ValueError("Invalid alarm timing")
        result[key]={"slot":rule["slot"],"signal":signal,"unit":unit,"direction":direction,
                     "threshold":str(threshold),"hysteresis":str(hysteresis),"delay":delay,"gap":gap}
    return result

def load_rules():
    try:
        with CONFIG.open("r",encoding="utf-8") as stream:
            meta=os.fstat(stream.fileno())
            if meta.st_uid!=0 or not stat.S_ISREG(meta.st_mode) or meta.st_mode&0o037 or meta.st_size>65536:
                raise ValueError("Unsafe rules file")
            return rules_from_config(json.load(stream))
    except FileNotFoundError:
        return {}

def empty_state():
    return {"version":1,"checked_at_utc":None,"rules":{},"events":[]}

def read_state(path=STATE):
    try:
        with path.open("r",encoding="utf-8") as stream:
            if os.fstat(stream.fileno()).st_size>1048576:
                raise ValueError("State too large")
            value=json.load(stream)
        if value.get("version")!=1 or not isinstance(value.get("rules"),dict) or not isinstance(value.get("events"),list):
            raise ValueError("Invalid state")
        return value
    except FileNotFoundError:
        return empty_state()

def write_state(value,path=STATE):
    fd,name=tempfile.mkstemp(prefix=".state-",dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as stream:
            json.dump(value,stream,ensure_ascii=False,separators=(",",":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name,0o640)
        os.replace(name,path)
    finally:
        if os.path.exists(name):
            os.unlink(name)

def transition(state,key,label,condition,stamp,delay,gap,definition):
    """Condition: True = enter, False = clear, None = unknown, 'hold' = hysteresis.
    Use strictly advancing observation timestamps; never count repeated old samples.
    """
    at=iso(stamp)
    old=state["rules"].get(key,{})
    if old.get("definition")!=definition:
        if old.get("phase")=="active":
            state["events"].append({"key":key,"label":old["label"],"kind":"unknown","at":at,"start":old.get("start"),"reason":"rule_changed"})
        old={}
    entry={**old,"label":label,"definition":definition}
    last=old.get("last")
    phase=old.get("phase","normal")
    def event(kind,reason=None):
        state["events"].append({"key":key,"label":label,"kind":kind,"at":at,
                               "start":entry.get("start"),"reason":reason})
    if condition is None:
        if phase=="active":
            event("unknown","data_unavailable")
        entry.update(phase="unknown",start=None,last=None)
    elif last and parse_time(at)<=parse_time(last):
        return
    else:
        if last and (parse_time(at)-parse_time(last)).total_seconds()>gap:
            if phase=="active":
                event("unknown","observation_gap")
            phase="normal"
            entry["start"]=None
        if condition is False:
            if phase=="active":
                event("recovered")
            entry.update(phase="normal",start=None)
        elif condition is True or (condition=="hold" and phase in ("pending","active")):
            if phase not in ("pending","active"):
                entry["start"]=at
                phase="pending"
            if phase=="pending" and (parse_time(at)-parse_time(entry["start"])).total_seconds()>=delay:
                phase="active"
                event("active")
            entry["phase"]=phase
        else:
            entry.update(phase="normal",start=None)
        entry["last"]=at
    state["rules"][key]=entry
    state["events"]=state["events"][-MAX_EVENTS:]

def rule_readings(select_latest, devices, enabled_slots, rules):
    """Fetch exact latest observations once per enabled physical slot.

    The web reader validates current binding, frame and poll after choosing
    the newest row. It also returns legacy archive rows for display, so the
    rule evaluator must require positive evidence even for a fresh value.
    """
    result = {}
    for slot in sorted(enabled_slots):
        keys = tuple(dict.fromkeys(r["signal"] for r in rules.values() if r["slot"] == slot))
        if not keys:
            continue
        for row in select_latest(devices[slot]["id"], keys):
            identity = (slot, row["signal_key"])
            # Ambiguous matches must never depend on SQL result order.
            result[identity] = row if identity not in result else None
    return result


def condition_for(rule,reading,now):
    if (not reading or reading.get("signal_key") != rule["signal"]
            or reading.get("register_verified") is not True
            or reading.get("ingest_source") != "rakurs_verified_decoder"
            or reading.get("quality") != "good"
            or reading.get("unit") != rule["unit"] or reading.get("value_decimal") is None):
        return None,now
    try:
        stamp=parse_time(reading.get("observed_at_utc"))
        age=(now-stamp).total_seconds()
        if not 0<=age<=rule["gap"]:
            return None,now
        n=decimal(reading["value_decimal"])
        t,h=decimal(rule["threshold"]),decimal(rule["hysteresis"])
    except (TypeError,ValueError,OverflowError):
        return None,now
    if rule["direction"]=="above":
        return (True if n>=t else False if n<t-h else "hold"),stamp
    return (True if n<=t else False if n>t+h else "hold"),stamp

def poll_is_fresh(poll,now,interval):
    if not poll or poll.get("quality")!="good" or poll.get("status")!="complete" or not poll.get("response_count") or poll.get("exception_count"):
        return False
    try:
        age=(now-parse_time(poll.get("observed_at_utc"))).total_seconds()
        return -30<=age<=max(180,2*int(interval)+10)
    except (ValueError,TypeError,OverflowError):
        return False

def run_once():
    from . import app as module
    now=utc_now()
    state=read_state()
    previous_events={json.dumps(item,sort_keys=True) for item in state["events"]}
    try:
        rules=load_rules()
        transition(state,"configuration","Конфігурація діагностики",False,now,0,180,"config-v1")
    except (OSError,ValueError,TypeError):
        rules={}
        transition(state,"configuration","Конфігурація діагностики",True,now,0,180,"config-v1")
    # Never carry a delay or active alarm across a change of evidence policy.
    rules = {key: dict(rule, evidence_policy="verified-register-v1") for key, rule in rules.items()}
    active_keys={"configuration","mysql","worker","slot_1","slot_2"}|{"signal_"+key for key in rules}
    observations=[]
    enabled_slots=set()
    telemetry={"state":"unavailable","reason":"database_unavailable","series":[]}
    from . import telemetry_quality
    try:
        with module.app.app_context():
            module.one("SELECT 1 AS n")
            health=module.collector_health()
            devices={d["slot_no"]:d for d in module.parallel_registered_devices()}
            observations.append(("worker","Modbus-агент",not health["collector_active"] if health["enabled"] else None,now,120,180,"worker-v1"))
            for slot in (1,2):
                d=devices.get(slot)
                bad=None
                if health["enabled"] and d and d.get("member_verified") and d.get("transport_verified"):
                    cfg=module.one("SELECT enabled,verified_connection FROM rakurs_device_settings WHERE device_id=%s",(d["id"],))
                    if cfg and cfg.get("enabled") and cfg.get("verified_connection"):
                        enabled_slots.add(slot)
                        poll=module.one("SELECT observed_at_utc,status,quality,response_count,exception_count "
                            "FROM rakurs_modbus_poll_runs WHERE device_id=%s "
                            "ORDER BY observed_at_utc DESC,id DESC LIMIT 1",(d["id"],))
                        bad=not poll_is_fresh(poll,now,health["interval_seconds"])
                observations.append(("slot_"+str(slot),"Канал читання Deye №"+str(slot),bad,now,120,180,"slot-v1"))
            readings = rule_readings(module.current_selected_signal_rows, devices, enabled_slots, rules)
            observed_now = utc_now()
            for key,rule in rules.items():
                reading = readings.get((rule["slot"], rule["signal"]))
                label="Deye №"+str(rule["slot"])+" · "+rule["signal"]
                condition,stamp=condition_for(rule,reading,observed_now)
                observations.append(("signal_"+key,label,condition,stamp,rule["delay"],rule["gap"],rule))
            try:
                telemetry=telemetry_quality.load(module.open_db,list(devices.values()),enabled_slots)
            except Exception as exc:
                telemetry={"state":"unavailable","reason":"cadence_query_failed","series":[]}
                print("RAKURS_TELEMETRY_QUALITY",type(exc).__name__,flush=True)
        transition(state,"mysql","Доступність даних MySQL",False,now,120,180,"mysql-v1")
        for observation in observations:
            transition(state,*observation)
    except Exception:
        transition(state,"mysql","Доступність даних MySQL",True,now,120,180,"mysql-v1")
        transition(state,"worker","Modbus-агент",None,now,120,180,"worker-v1")
        for slot in (1,2):
            transition(state,"slot_"+str(slot),"Канал читання Deye №"+str(slot),None,now,120,180,"slot-v1")
        for key,rule in rules.items():
            transition(state,"signal_"+key,"Deye №"+str(rule["slot"])+" · "+rule["signal"],None,now,rule["delay"],rule["gap"],rule)
    state["telemetry_quality"]=telemetry
    for slot,group,fresh_bad,cadence_bad in telemetry_quality.group_conditions(telemetry):
        label={"core":"Основні вимірювання","gen":"GEN (діагностика)" if slot==2 else "GEN","counters":"Лічильники"}[group]
        for suffix,condition in (("freshness",fresh_bad),("cadence",cadence_bad)):
            key=f"telemetry_{slot}_{group}_{suffix}"
            active_keys.add(key)
            transition(state,key,f"Deye №{slot} · {label} · "+("актуальність" if suffix=="freshness" else "періодичність"),
                       condition,now,0,180,"telemetry-v1")
    for key in list(state["rules"]):
        if key not in active_keys:
            old=state["rules"].pop(key)
            if old.get("phase")=="active":
                state["events"].append({"key":key,"label":old["label"],"kind":"unknown","at":iso(now),"start":old.get("start"),"reason":"rule_removed"})
    state["checked_at_utc"]=iso(now)
    state["events"]=state["events"][-MAX_EVENTS:]
    write_state(state)
    # Journal only transitions, no credentials, addresses or raw telemetry.
    for item in state["events"]:
        if json.dumps(item,sort_keys=True) not in previous_events:
            print("RAKURS_ALERT",item["key"],item["kind"],flush=True)
    return state

def public_status():
    try:
        value=read_state()
        at=value.get("checked_at_utc")
        recent=bool(at and -30<=(utc_now()-parse_time(at)).total_seconds()<=180)
        return {"state":"running" if recent else "stale" if at else "not_installed",
                "checked_at_utc":at,"rules":[{"key":key,"label":item["label"],"phase":item["phase"],
                "start":item.get("start"),"last":item.get("last")} for key,item in value["rules"].items()],
                "events":value["events"][-100:],
                "telemetry_quality":value.get("telemetry_quality",{"state":"not_installed","series":[]}) if recent else {"state":"stale","series":[]}}
    except (ValueError,OSError,TypeError,KeyError):
        return {"state":"unavailable","rules":[],"events":[]}

if __name__=="__main__":
    run_once()
