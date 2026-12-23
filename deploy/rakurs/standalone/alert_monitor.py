"""Read-only periodic RAKURS operational monitoring.
Only diagnostic episode metadata and the monitor checkpoint are persisted in the systemd StateDirectory.
No Modbus connection, no MySQL writes, no external notification channel.
"""
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
import json
import hashlib
import sqlite3
from contextlib import closing
from time import monotonic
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

def read_legacy_state(path=STATE):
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

def write_legacy_state(value,path=STATE):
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

# Only operational transition metadata lives here. Telemetry remains in MySQL.
# The SQLite transaction is canonical; state.json is a compatibility projection.
def incident_path(path=STATE):
    return path.with_name("incidents.sqlite3")


def incident_reader(path):
    return sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2)


def read_state(path=STATE):
    journal=incident_path(path)
    if not journal.exists():
        return read_legacy_state(path)
    with closing(incident_reader(journal)) as db:
        row=db.execute("SELECT payload FROM monitor_state WHERE id=1").fetchone()
    if row is None:
        raise ValueError("Missing canonical monitor state")
    value=json.loads(row[0])
    if value.get("version")!=1 or not isinstance(value.get("rules"),dict) or not isinstance(value.get("events"),list):
        raise ValueError("Invalid canonical monitor state")
    return value


def event_record(item):
    # Hash only normalized transition metadata; do not archive raw measurements.
    record={k:item.get(k) for k in ("key","label","kind","at","start","reason")}
    if (not isinstance(record["key"],str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,127}",record["key"])
            or record["kind"] not in ("active","recovered","unknown")
            or not isinstance(record["label"],str) or len(record["label"])>512
            or (record["reason"] is not None and (not isinstance(record["reason"],str) or len(record["reason"])>128))):
        raise ValueError("Invalid operational transition")
    record["at"]=iso(record["at"])
    record["start"]=iso(record["start"]) if record["start"] is not None else None
    payload=json.dumps(record,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    return hashlib.sha256(payload.encode()).hexdigest(),payload


def commit_incidents(journal,value,seed=()):
    from contextlib import closing
    with closing(sqlite3.connect(journal,timeout=5)) as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA journal_mode=DELETE")
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS monitor_state(id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS incidents(id INTEGER PRIMARY KEY AUTOINCREMENT,fingerprint TEXT NOT NULL UNIQUE,payload TEXT NOT NULL)")
            for item in [*seed,*value["events"]]:
                fingerprint,payload=event_record(item)
                db.execute("INSERT INTO incidents(fingerprint,payload) SELECT ?,? WHERE NOT EXISTS (SELECT 1 FROM incidents WHERE fingerprint=?)",(fingerprint,payload,fingerprint))
            db.execute("INSERT INTO monitor_state(id,payload) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                       (json.dumps(value,ensure_ascii=False,separators=(",",":")),))


def write_state(value,path=STATE):
    journal=incident_path(path)
    if journal.exists():
        commit_incidents(journal,value)
    else:
        # Seed all surviving legacy events before publishing the new store.
        # A failed first transaction must not leave an empty canonical journal.
        seed=read_legacy_state(path)["events"]
        fd,name=tempfile.mkstemp(prefix=".incidents-",dir=path.parent)
        os.close(fd)
        tmp=Path(name)
        try:
            commit_incidents(tmp,value,seed)
            os.chmod(tmp,0o600)
            os.replace(tmp,journal)
            fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            tmp.unlink(missing_ok=True)
    # A projection failure cannot roll back the canonical transaction.
    write_legacy_state(value,path)


def incident_history(*,snapshot=None,before=None,kind="",search="",limit=50,path=STATE):
    from contextlib import closing
    journal=incident_path(path)
    if (type(limit) is not int or not 1<=limit<=100 or kind not in ("","active","recovered","unknown")
            or not isinstance(search,str) or len(search)>120 or any(ord(c)<32 for c in search)
            or (snapshot is not None and (type(snapshot) is not int or not 0<=snapshot<=9223372036854775807))
            or (before is not None and (type(before) is not int or snapshot is None or not 1<=before<=snapshot))):
        raise ValueError("Invalid incident filter")
    if not journal.exists():
        return {"state":"not_installed","events":[],"snapshot":"0","has_more":False,"next_before":None}
    with closing(incident_reader(journal)) as db:
        deadline=monotonic()+2
        db.set_progress_handler(lambda: int(monotonic()>deadline),1000)
        db.create_function("casefold",1,lambda value: (value or "").casefold(),deterministic=True)
        high=db.execute("SELECT COALESCE(MAX(id),0) FROM incidents").fetchone()[0] if snapshot is None else snapshot
        where=["id<=?"];args=[high]
        if before is not None:
            where.append("id<?");args.append(before)
        if kind:
            where.append("json_extract(payload,'$.kind')=?");args.append(kind)
        if search:
            where.append("(instr(casefold(json_extract(payload,'$.key')),casefold(?))>0 OR instr(casefold(json_extract(payload,'$.label')),casefold(?))>0)")
            args.extend((search,search))
        rows=db.execute("SELECT id,payload FROM incidents WHERE "+" AND ".join(where)+" ORDER BY id DESC LIMIT ?",(*args,limit+1)).fetchall()
    events=[dict(json.loads(payload),id=str(i)) for i,payload in rows[:limit]]
    more=len(rows)>limit
    return {"state":"available","source":"local_operational_incidents","snapshot":str(high),"events":events,
            "has_more":more,"next_before":events[-1]["id"] if more else None,"limit":limit,
            "retrospective":False,"physical_alarm_verified":False}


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

# Five minutes of physical attempts. A failed poll can precede the latest
# success even when both arrived between two executions of the monitor.
POLL_WINDOW = 300
POLL_CAP = 1024
DECODE_GRACE = 30  # Same limit as the PV cadence sentinel, not a process SLA.
POLL_SQL = """
SELECT /*+ MAX_EXECUTION_TIME(800) */ p.id,p.observed_at_utc,p.status,p.quality,
       p.request_count,p.response_count,p.exception_count,fp.created_at_utc AS fingerprint_at
FROM rakurs_modbus_poll_runs p
LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id
WHERE p.device_id=%s AND p.slave_id=%s AND p.transport IN ('gateway','modbus-tcp')
  AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan')
  AND p.observed_at_utc BETWEEN %s AND %s
ORDER BY p.observed_at_utc DESC,p.id DESC LIMIT %s
"""

# Examine the most recent mature, successfully archived PV frame, even if
# decoding failed. Do not search backwards for a passing observation.
# Evidence is accepted under the binding revision or under an operator-approved
# identity variant of it, the same predicate the API uses. Strict equality here
# reported a false "no PV confirmation" for every variant-stamped frame.
DECODE_SQL = """
SELECT /*+ MAX_EXECUTION_TIME(900) */ p.id AS poll_id,f.id AS frame_id,
       f.captured_at_utc,fp.created_at_utc AS fingerprint_at,
       fs.received_at_utc AS field_at,m.received_at_utc AS signal_at
FROM rakurs_modbus_poll_runs p
JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id
JOIN rakurs_modbus_frames f ON f.poll_id=p.id AND f.device_id=p.device_id
JOIN rakurs_decoder_bindings b ON b.device_id=p.device_id AND b.enabled=1
 AND b.serial_number=%s AND b.function_code=f.function_code AND f.start_address<=b.start_address
 AND b.start_address+COALESCE(CAST(JSON_UNQUOTE(JSON_EXTRACT(b.rule_json,'$.word_offsets[last]')) AS UNSIGNED)+1,b.word_count)
     <=f.start_address+f.requested_count AND b.approved_at_utc<=f.captured_at_utc
JOIN rakurs_modbus_fields k ON k.id=b.field_id AND k.field_key='p3_0220'
JOIN rakurs_signals s ON s.id=b.signal_id AND s.signal_key='pv_power'
LEFT JOIN rakurs_decoded_evidence e ON e.device_id=b.device_id AND e.field_id=b.field_id
 AND e.observed_at_utc=f.captured_at_utc AND e.poll_id=p.id AND e.frame_id=f.id
 AND e.signal_id=s.id AND (e.mapping_revision=b.mapping_revision OR COALESCE(JSON_CONTAINS(b.identity_variants_json,JSON_OBJECT('base_revision',b.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1)
LEFT JOIN rakurs_modbus_field_samples fs ON fs.device_id=e.device_id AND fs.field_id=e.field_id
 AND fs.observed_at_utc=e.observed_at_utc AND fs.ingest_source='rakurs_verified_decoder'
 AND fs.quality='good' AND fs.value_decimal IS NOT NULL
LEFT JOIN rakurs_samples m ON m.device_id=e.device_id AND m.signal_id=e.signal_id
 AND m.observed_at_utc=e.observed_at_utc AND m.ingest_source='rakurs_verified_decoder'
 AND m.quality='good' AND m.value_decimal IS NOT NULL
WHERE p.device_id=%s AND p.slave_id=%s AND p.transport IN ('gateway','modbus-tcp')
 AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan')
 AND p.quality='good' AND p.status='complete' AND p.response_count>0
 AND p.request_count=p.response_count AND p.exception_count=0
 AND f.status='ok' AND f.function_code=3
 AND p.observed_at_utc BETWEEN %s AND %s AND fp.created_at_utc<=%s
ORDER BY f.captured_at_utc DESC,f.id DESC LIMIT 1
"""


def decode_status(frame, now):
    if not frame:
        return {"state": "no_eligible_frame"}
    result = {key: frame[key] for key in ("poll_id", "frame_id")}
    capture, raw = (parse_time(frame[key]) for key in ("captured_at_utc", "fingerprint_at"))
    if not capture <= raw <= now:
        return dict(result, state="clock_mismatch")
    if (now - raw).total_seconds() > 120:
        return dict(result, state="stale_frame")
    if frame["field_at"] is None or frame["signal_at"] is None:
        return dict(result, state="evidence_missing", field_present=frame["field_at"] is not None,
                    signal_present=frame["signal_at"] is not None)
    stamps = [parse_time(frame[key]) for key in ("field_at", "signal_at")]
    if min(stamps) < raw or max(stamps) > now:
        return dict(result, state="clock_mismatch")
    lag = (max(stamps) - raw).total_seconds()
    return dict(result, state="delayed" if lag > DECODE_GRACE else "on_time",
                decode_seconds=lag, capture_to_archive_seconds=(raw - capture).total_seconds())


def channel_status(module, device, interval, now):
    identity = (device["id"], device["modbus_address"])
    hi = now.astimezone(timezone.utc).replace(tzinfo=None)
    bounds = identity + (hi - timedelta(seconds=POLL_WINDOW), hi)
    attempts = module.rows(POLL_SQL, bounds + (POLL_CAP + 1,))
    if len(attempts) > POLL_CAP:
        return {"state": "overflow", "decoder": {"state": "unknown"}}
    def success(p):
        return (p["status"] == "complete" and p["quality"] == "good"
                and p["request_count"] == p["response_count"] > 0 and p["exception_count"] == 0)
    failed = [not success(p) for p in attempts]
    unknown = sum(p["fingerprint_at"] is None for p, bad in zip(attempts, failed) if not bad)
    latest = attempts[0] if attempts else None
    if not latest or failed[0] or not poll_is_fresh(latest, now, interval):
        state = "failed" if latest and failed[0] else "stale_or_absent"
    elif latest["fingerprint_at"] is None or parse_time(latest["fingerprint_at"]) > now:
        state = "unverified"
    else:
        state = "fresh"
    decoder = {"state": "unknown"}
    if state == "fresh":
        try:
            frame = module.one(DECODE_SQL, (device["serial_number"],) + bounds + (hi - timedelta(seconds=DECODE_GRACE),))
            decoder = decode_status(frame, utc_now())
        except Exception:
            decoder = {"state": "probe_failed"}
    return dict(state=state, polls=len(attempts), failed_polls=sum(failed),
                missing_fingerprints=unknown, latest_poll_id=latest["id"] if latest else None,
                failure_runs=sum(bad and (i == 0 or not failed[i-1]) for i,bad in enumerate(failed)),
                exception_polls=sum(p["exception_count"] > 0 for p in attempts),
                requests=sum(p["request_count"] for p in attempts),
                responses=sum(p["response_count"] for p in attempts), decoder=decoder)


def channel_rules(slot, report):
    status = report["state"]
    bad = (status != "fresh") if status in ("fresh", "failed", "stale_or_absent") else None
    recent = bool(report["failed_polls"]) if report.get("polls") else None
    decoder = report["decoder"]["state"]
    yield f"slot_{slot}", f"Канал читання Deye №{slot}", bad, 120
    yield f"attempts_{slot}", f"Deye №{slot} · невдалі опитування за 5 хв", recent, 0
    yield f"archive_{slot}", f"Deye №{slot} · немає відбитка опитування за 5 хв", (
        bool(report["missing_fingerprints"]) if report.get("polls") else None), 0
    yield f"decode_{slot}", f"Deye №{slot} · затримка обробки PV понад 30 с", (
        decoder == "delayed" if decoder in ("on_time", "delayed") else None), 0
    yield f"evidence_{slot}", f"Deye №{slot} · бракує підтвердження PV після 30 с", (
        decoder == "evidence_missing" if decoder in ("on_time", "delayed", "evidence_missing") else None), 0


def run_once(*, persist=True):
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
    enabled_slots=set()
    telemetry={"state":"unavailable","reason":"database_unavailable","series":[]}
    channels = {slot: {"state": "unknown", "decoder": {"state": "unknown"}} for slot in (1,2)}
    diagnostics = []
    worker_bad = mysql_bad = None
    readings = {}
    from . import telemetry_quality
    with module.app.app_context():
        try:
            module.one("SELECT 1 AS n")
            mysql_bad = False
        except Exception:
            mysql_bad = True
        if not mysql_bad:
            health = {"enabled": False}
            try:
                health = module.collector_health()
                if health["enabled"]:
                    worker_bad = not health["worker_online"]
                devices = {d["slot_no"]: d for d in module.parallel_registered_devices()}
            except Exception:
                diagnostics.append("inventory")
                devices = {}
            for slot in (1,2):
                d = devices.get(slot)
                if not d or not health["enabled"] or not d.get("member_verified") or not d.get("transport_verified"):
                    continue
                try:
                    cfg = module.one("SELECT enabled,verified_connection FROM rakurs_device_settings WHERE device_id=%s", (d["id"],))
                    if not cfg or not cfg.get("enabled") or not cfg.get("verified_connection"):
                        continue
                    enabled_slots.add(slot)
                    channels[slot] = channel_status(module, d, health["interval_seconds"], utc_now())
                    if channels[slot]["decoder"]["state"] == "probe_failed":
                        diagnostics.append(f"decoder_{slot}")
                    if channels[slot]["state"] == "overflow":
                        diagnostics.append(f"window_{slot}")
                except Exception:
                    diagnostics.append(f"channel_{slot}")
                if slot in enabled_slots:
                    try:
                        readings.update(rule_readings(module.current_selected_signal_rows, devices, {slot}, rules))
                    except Exception:
                        diagnostics.append(f"thresholds_{slot}")
            try:
                telemetry = telemetry_quality.load(module.open_db, list(devices.values()), enabled_slots)
            except Exception:
                diagnostics.append("cadence")
                telemetry = {"state":"unavailable","reason":"cadence_query_failed","series":[]}
    # A probe failure is not evidence of MySQL being offline or a hardware alarm.
    transition(state,"mysql","Доступність даних MySQL",mysql_bad,now,120,180,"mysql-v1")
    transition(state,"worker","Modbus-агент",worker_bad,now,120,180,"heartbeat-v2")
    active_keys.add("diagnostics")
    transition(state,"diagnostics","Помилка збору діагностики",
               None if mysql_bad else bool(diagnostics),now,0,180,"diagnostics-v1")
    for slot, report in channels.items():
        for key, label, bad, delay in channel_rules(slot, report):
            active_keys.add(key)
            transition(state,key,label,bad,now,delay,180,"channel-v2")
    state["pipeline"] = {"slots":[dict(slot=slot,**report) for slot, report in channels.items()],
                         "failed_probes":diagnostics, "window_seconds":POLL_WINDOW,
                         "sentinel":"pv_power", "decode_grace_seconds":DECODE_GRACE}
    observed_now = utc_now()
    for key,rule in rules.items():
        reading = readings.get((rule["slot"], rule["signal"]))
        label = "Deye №"+str(rule["slot"])+" · "+rule["signal"]
        condition,stamp = condition_for(rule,reading,observed_now)
        transition(state,"signal_"+key,label,condition,stamp,rule["delay"],rule["gap"],rule)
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
    if not persist:
        return state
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
                "pipeline":value.get("pipeline") if recent else None,
                "telemetry_quality":value.get("telemetry_quality",{"state":"not_installed","series":[]}) if recent else {"state":"stale","series":[]}}
    except (ValueError,OSError,TypeError,KeyError,sqlite3.Error):
        return {"state":"unavailable","rules":[],"events":[]}

if __name__=="__main__":
    run_once()
