"""RAKURS standalone read-only API backed EXCLUSIVELY by LAN MySQL rakurs.

No Home Assistant, Recorder, SQLite or Modbus polling. Auth writes only to MySQL users/attempts.
Localhost-only backend. User authentication is mandatory before any data read.
"""
from __future__ import annotations

import json
import logging
import os
import re
import stat
from datetime import datetime, timezone, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo
from decimal import Decimal
from pathlib import Path
from time import perf_counter, monotonic
from threading import Lock
from collections import OrderedDict
from copy import deepcopy

import pymysql
from flask import Flask, abort, g, jsonify, render_template, request, redirect, url_for
from .parallel_support import MODEL as PARALLEL_MODEL, SIGNAL_KEYS as PARALLEL_SIGNAL_KEYS, describe_topology
from .mysql_transport import mysql_connect, mysql_transport_state

ROOT = Path(__file__).resolve().parents[1]
CATALOG_FILE = ROOT / "signal_catalog.json"
HOST = "192.168.5.30"
PORT = 3306
SCHEMA = "rakurs"
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,127}$")
MAX_KEYS = 24
MAX_HISTORY = 1000
_ENGINEERING_EXPORT_LOCK = Lock()
LOGGER = logging.getLogger("rakurs.standalone")

app = Flask(__name__, static_folder="static", template_folder="templates")
app.config.update(JSON_SORT_KEYS=False, DEBUG=False, MAX_CONTENT_LENGTH=65536)


class ConfigurationError(Exception):
    """Missing or unsafe application database credentials."""


def _password() -> str:
    secret_path = os.environ.get("RAKURS_DB_PASSWORD_FILE")
    if not secret_path:
        raise ConfigurationError("Password file path not configured")
    path = Path(secret_path).expanduser()
    try:
        meta = path.stat()
    except OSError as exc:
        raise ConfigurationError("Password file unavailable") from exc
    if not stat.S_ISREG(meta.st_mode) or meta.st_mode & 0o077:
        raise ConfigurationError("Password file must be regular with mode 0600")
    if meta.st_uid != os.geteuid():
        raise ConfigurationError("Password file owner must equal service UID")
    password = path.read_text(encoding="utf-8").rstrip("\r\n")
    if not password:
        raise ConfigurationError("Empty password file")
    return password


def open_db():
    user = os.environ.get("RAKURS_DB_USER", "").strip()
    if not user or not re.fullmatch(r"[A-Za-z0-9_]{1,32}", user):
        raise ConfigurationError("Dedicated read-only database user required")
    try:
        return mysql_connect(
            host=HOST, port=PORT, database=SCHEMA, user=user, password=_password(),
            cursorclass=pymysql.cursors.DictCursor, charset="utf8mb4",
            autocommit=True, connect_timeout=4, read_timeout=6, write_timeout=4,
        )
    except RuntimeError as exc:
        raise ConfigurationError('MySQL trust anchor or transport policy invalid') from exc


import fcntl
import tempfile
import threading

_DB_LOCAL = threading.local()
_DB_POOL_ENABLED = os.environ.get("RAKURS_DB_POOL", "1") != "0"
_DB_MAX_IDLE_SECONDS = 240.0


def _export_lock_path() -> Path:
    base = os.environ.get("RUNTIME_DIRECTORY") or tempfile.gettempdir()
    return Path(base) / "rakurs-engineering-export.lock"


def _acquire_engineering_export_lock():
    if not _ENGINEERING_EXPORT_LOCK.acquire(blocking=False):
        return None
    fd = None
    try:
        fd = os.open(str(_export_lock_path()), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        _ENGINEERING_EXPORT_LOCK.release()
        return None


def _release_engineering_export_lock(fd):
    try:
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
    except OSError:
        pass
    finally:
        _ENGINEERING_EXPORT_LOCK.release()


def _pooled_db():
    db = getattr(_DB_LOCAL, "conn", None)
    last_used = getattr(_DB_LOCAL, "last_used", 0.0)
    if db is not None:
        try:
            if db.open and (monotonic() - last_used) <= _DB_MAX_IDLE_SECONDS:
                db.ping(reconnect=False)
                return db, True
        except (pymysql.MySQLError, OSError):
            pass
        try:
            if db.open:
                db.close()
        except (pymysql.MySQLError, OSError):
            pass
        _DB_LOCAL.conn = None
    db = open_db()
    _DB_LOCAL.conn = db
    _DB_LOCAL.last_used = monotonic()
    return db, False


def conn():
    if "mysql" not in g:
        started = perf_counter()
        if _DB_POOL_ENABLED and not app.testing:
            db, reused = _pooled_db()
            g.mysql = db
            g.mysql_pooled = True
            g.db_connect_ms = 0.0 if reused else (perf_counter()-started)*1000
        else:
            g.mysql = open_db()
            g.mysql_pooled = False
            g.db_connect_ms = (perf_counter()-started)*1000
    return g.mysql


@app.teardown_appcontext
def close_connection(error):
    db = g.pop("mysql", None)
    pooled = g.pop("mysql_pooled", False)
    if db is None:
        return
    if pooled and db is getattr(_DB_LOCAL, "conn", None) and error is None and db.open:
        try:
            db.rollback()
            db.autocommit(True)
            _DB_LOCAL.last_used = monotonic()
            return
        except (pymysql.MySQLError, OSError):
            _DB_LOCAL.conn = None
    elif db is getattr(_DB_LOCAL, "conn", None):
        _DB_LOCAL.conn = None
    try:
        if getattr(db, "open", True):
            db.close()
    except (pymysql.MySQLError, OSError):
        pass


def _read_query(sql, params, single=False):
    db = conn()
    started = perf_counter()
    try:
        with db.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchone() if single else list(cur.fetchall())
    finally:
        g.db_read_ms = g.get("db_read_ms", 0.0) + (perf_counter()-started)*1000
        g.db_read_count = g.get("db_read_count", 0) + 1


def rows(sql: str, params=()):
    return _read_query(sql, params)


def one(sql: str, params=()):
    return _read_query(sql, params, single=True)


# Bounded process-local cache: only explicitly allowed data payloads, not
# authentication, configuration, health decisions, or HTTP responses.
_READ_CACHE = OrderedDict()
_READ_CACHE_LOCK = Lock()
_READ_CACHE_MAX = 32


def read_cache_ttl(name, default):
    if app.testing:
        return 0
    try:
        return max(0, min(15, int(os.environ.get(name, str(default)))))
    except ValueError:
        return 0


def cached_read(key, ttl, loader, *, cacheable=None):
    if not ttl:
        g.read_cache_state = "bypass"
        return loader()
    started = monotonic()
    with _READ_CACHE_LOCK:
        entry = _READ_CACHE.get(key)
        if entry is not None and started < entry[0]:
            _READ_CACHE.move_to_end(key)
            g.read_cache_state = "hit"
            return deepcopy(entry[1])
        _READ_CACHE.pop(key, None)
    g.read_cache_state = "miss"
    # Never hold the cache lock across a database operation. Errors are
    # propagated; expired values are not returned as a fallback.
    result = loader()
    if cacheable is not None and not cacheable(result):
        return result
    with _READ_CACHE_LOCK:
        # An overlapping slower read must not replace a newer result.
        existing = _READ_CACHE.get(key)
        if existing is None or existing[0] <= started + ttl:
            _READ_CACHE[key] = (started + ttl, deepcopy(result))
            _READ_CACHE.move_to_end(key)
        while len(_READ_CACHE) > _READ_CACHE_MAX:
            _READ_CACHE.popitem(last=False)
    return result


def cached_grid_report(kind, day, devices, loader, *, slot=None):
    """Short-lived successful archive reports only; never cache failures.

    The live registration is read on every request. The original cutoff
    remains in the returned report, and fresh=1 bypasses the cache.
    """
    if kind not in ("verified_grid_day","verified_grid_state"):
        raise ValueError("Unknown grid report kind")
    from .paired_snapshot import physical_pair
    ttl=read_cache_ttl("RAKURS_GRID_REPORT_CACHE_SECONDS",15)
    if request.args.get("fresh")=="1" or physical_pair(devices) is None:
        ttl=0
    identity=json.dumps(serialize(sorted(devices,key=lambda d:d["slot_no"])),
                        sort_keys=True,separators=(",",":"))
    key=("grid_archive_v1",kind,day.isoformat(),slot,identity)
    return cached_read(key,ttl,loader,cacheable=lambda r:(
        isinstance(r,dict) and r.get("state")=="available"))


def serialize(value):
    if isinstance(value, dict):
        return {k: serialize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [serialize(v) for v in value]
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, Decimal):
        return str(value)
    return value


def timed_stage(name,loader,*args,**kwargs):
    """Fixed internal labels only; no query values, SQL, or user identifiers."""
    started=perf_counter()
    try:return loader(*args,**kwargs)
    finally:
        timings=g.setdefault("analytics_timings",{})
        timings[name]=timings.get(name,0)+(perf_counter()-started)*1000


@app.before_request
def localhost_only():
    g.request_started = perf_counter()
    if request.remote_addr not in {"127.0.0.1", "::1"}:
        abort(403)


@app.after_request
def secure_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    if request.endpoint == "static" and request.path != "/static/rakurs-sw.js" and response.status_code in (200, 304):
        # Mutable filenames require revalidation even with a version query.
        # Only the pinned, versioned upstream ECharts file is immutable.
        response.headers["Cache-Control"] = ("public, max-age=31536000, immutable" if request.path == "/static/vendor/echarts-6.1.0.common.min.js" else "public, max-age=0, must-revalidate")
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; "
         "font-src 'self'; worker-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    )
    if request.path == "/static/rakurs-sw.js":
        response.headers["Service-Worker-Allowed"] = "/"
    # Authenticated successful reads expose timings only, never SQL text,
    # device identifiers, credentials or query arguments.
    if (request.method == "GET" and request.path.startswith("/api/v1/")
            and response.status_code == 200 and g.get("rakurs_user")
            and "request_started" in g):
        app_ms = (perf_counter()-g.request_started)*1000
        response.headers["Server-Timing"] = (
            f'app;dur={app_ms:.2f}, dbconnect;dur={g.get("db_connect_ms",0):.2f}, '
            f'dbread;dur={g.get("db_read_ms",0):.2f};desc="{g.get("db_read_count",0)} reads"')
        if g.get("read_cache_state"):
            response.headers["Server-Timing"] += f', readcache;desc="{g.read_cache_state}"'
        for label,ms in g.get("analytics_timings",{}).items():
            response.headers["Server-Timing"] += f", {label};dur={ms:.2f}"
    return response


@app.errorhandler(pymysql.MySQLError)
@app.errorhandler(ConfigurationError)
@app.errorhandler(OSError)
def database_error(error):
    # Log actionable error number and route, not SQL, credentials or payload.
    code = error.args[0] if isinstance(error, pymysql.MySQLError) and error.args and isinstance(error.args[0], int) else None
    LOGGER.warning("Database failure: type=%s mysql_errno=%s endpoint=%s", type(error).__name__, code, request.endpoint)
    return jsonify({"data_source": "mysql", "error": "База Rakurs недоступна"}), 503


# Primary Rakurs page contains server-rendered MySQL readings as well as
# the existing JavaScript dashboard. It is never a separate demo page.
HOME_METRICS = (
    ("pv_power", "Генерація PV", "☀"),
    ("load_power", "Навантаження", "⌂"),
    ("grid_power", "Потужність мережі", "⌁"),
    ("battery_soc", "Заряд АКБ", "▣"),
    ("battery_power", "Потужність АКБ", "↯"),
    ("inverter_temperature", "Температура інвертора", "♨"),
    ("pv_energy_today", "Виробіток за добу", "◉"),
    ("load_energy_today", "Споживання за добу", "▥"),
)


def primary_device_id():
    """Default single-device overview is slot 1 of the SAME two-Deye group.

    A legacy standalone device, even with an earlier numeric id, never
    becomes the source for home KPIs, history, charts or Modbus. Never
    add the readings of two Deye units without verified topology.
    """
    if not hasattr(g, "primary_device"):
        found = one(
            "SELECT d.id AS id FROM rakurs_devices AS d "
            "JOIN rakurs_parallel_members AS pm ON pm.device_id=d.id "
            "JOIN rakurs_parallel_groups AS pg ON pg.id=pm.group_id "
            "WHERE pg.group_key=%s AND pm.slot_no IN (1,2) "
            "AND d.model LIKE %s "
            "ORDER BY pm.slot_no, "
            "CASE WHEN pm.member_kind='physical' AND pm.member_verified=1 "
            "THEN 0 WHEN pm.member_kind='physical' THEN 1 ELSE 2 END, "
            "CASE WHEN d.kind='inverter' THEN 0 ELSE 1 END, d.id LIMIT 1",
            ("deye_sun20k_parallel_shared_battery", "%" + PARALLEL_MODEL + "%"),
        )
        g.primary_device = found["id"] if found else None
    return g.primary_device

def selected_overview_device_id():
    """Select one of the two registered Deye slots for legacy metrics APIs.

    A missing parameter means slot 1. No other database device may be
    selected, so an old standalone Deye is never mixed into these views.
    """
    key = request.args.get("device", "").strip()
    if not key:
        return primary_device_id()
    if not KEY_RE.fullmatch(key):
        abort(400, description="Некоректний ключ інвертора")
    candidate = next(
        (item for item in parallel_registered_devices()
         if item["device_key"] == key),
        None,
    )
    if candidate is None:
        abort(404, description="Інвертор відсутній у парі Deye")
    return candidate["id"]


def current_selected_signal_rows(device_id, keys=None):
    """Latest selected-device reports; reject stale physical provenance.

    Choose the exact latest row before the evidence predicate; never search
    backwards for a passing row. Legacy archive rows remain legacy.
    MySQL 8.0.45 chose the time-only index for absent signals; explicitly
    constrain both lookups to the existing (device, signal, time) primary key.
    """
    if device_id is None:
        return []
    # Keep unscoped diagnostic behavior; web callers supply explicit keys.
    params = (device_id, device_id)
    where = ""
    source = (
        "FROM rakurs_signals s "
        "STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY) ON m.device_id=%s AND m.signal_id=s.id "
        "AND m.observed_at_utc=(SELECT mx.observed_at_utc FROM rakurs_samples mx FORCE INDEX (PRIMARY) "
        "WHERE mx.device_id=%s AND mx.signal_id=s.id "
        "ORDER BY mx.observed_at_utc DESC LIMIT 1) ")
    if keys is not None:
        keys = tuple(dict.fromkeys(keys))
        if not keys:
            return []
        where = "AND s.signal_key IN (" + ",".join(["%s"]*len(keys)) + ") "
        catalog=rows("SELECT id,signal_key FROM rakurs_signals WHERE signal_key IN ("+
                     ",".join(["%s"]*len(keys))+")",keys)
        ids=tuple(dict.fromkeys(r["id"] for r in catalog))
        if not ids:
            return []
        branch=("SELECT * FROM (SELECT mx.device_id,mx.signal_id,mx.value_decimal,mx.quality,"
                "mx.observed_at_utc,mx.ingest_source,mx.raw_value FROM rakurs_samples mx "
                "FORCE INDEX (PRIMARY) WHERE mx.device_id=%s AND mx.signal_id=%s "
                "ORDER BY mx.observed_at_utc DESC LIMIT 1) AS latest_signal")
        source=("FROM ("+" UNION ALL ".join(branch for _ in ids)+") AS m "
                "STRAIGHT_JOIN rakurs_signals s ON s.id=m.signal_id ")
        params=tuple(v for sid in ids for v in (device_id,sid))+keys
    # Compare the actual projection with its field sample, including unit conversion.
    # HEX keeps unit identity case-sensitive on case-insensitive MySQL collations.
    def unit_sql(column):
        aliases = {"В":"V","А":"A","Гц":"Hz","кВт":"kW","Вт":"W",
                   "кВт·год":"kWh","кВт·г":"kWh","А·год":"Ah","А·г":"Ah"}
        cases = " ".join(f"WHEN HEX('{src}') THEN HEX('{dst}')" for src,dst in aliases.items())
        return f"(CASE HEX({column}) {cases} ELSE HEX({column}) END)"
    field_unit, signal_unit = unit_sql("mf.unit"), unit_sql("s.unit")
    exact_value = (
        "JOIN rakurs_modbus_fields mf ON mf.id=b.field_id "
        "AND (m.quality<>'good' OR m.value_decimal IS NULL OR ("
        f"({field_unit}={signal_unit} AND fs.value_decimal=m.value_decimal) OR "
        f"({field_unit}=HEX('W') AND {signal_unit}=HEX('kW') AND fs.value_decimal=m.value_decimal*1000) OR "
        f"({field_unit}=HEX('kW') AND {signal_unit}=HEX('W') AND fs.value_decimal*1000=m.value_decimal))) ")
    result = rows(
        "SELECT s.signal_key,s.label_uk,s.unit,m.value_decimal,m.raw_value,"
        "m.quality,m.observed_at_utc,m.ingest_source "+source+
        "WHERE (NOT (m.ingest_source <=> 'rakurs_verified_decoder') OR EXISTS ("
        "SELECT 1 FROM rakurs_decoder_bindings b "
        "JOIN rakurs_devices d ON d.id=b.device_id AND d.kind='inverter' "
        "AND d.serial_number=b.serial_number "
        "JOIN rakurs_parallel_members pm ON pm.device_id=b.device_id "
        "AND pm.member_kind='physical' AND pm.member_verified=1 AND pm.transport_verified=1 "
        "JOIN rakurs_decoded_evidence e ON e.device_id=b.device_id AND e.field_id=b.field_id "
        "AND e.signal_id=s.id AND (e.mapping_revision=b.mapping_revision OR COALESCE(JSON_CONTAINS(b.identity_variants_json,JSON_OBJECT('base_revision',b.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1) "
        "AND e.observed_at_utc=m.observed_at_utc "
        "JOIN rakurs_modbus_field_samples fs ON fs.device_id=e.device_id AND fs.field_id=e.field_id "
        "AND fs.observed_at_utc=e.observed_at_utc AND fs.quality='good' "
        "AND fs.ingest_source='rakurs_verified_decoder' AND fs.value_decimal IS NOT NULL "
        + exact_value +
        "JOIN rakurs_modbus_frames rf ON rf.id=e.frame_id AND rf.poll_id=e.poll_id "
        "AND rf.device_id=e.device_id AND rf.captured_at_utc=e.observed_at_utc "
        "AND rf.status='ok' AND rf.function_code=b.function_code AND rf.function_code IN (3,4) "
        "AND rf.start_address<=b.start_address "
        "AND b.start_address+COALESCE(CAST(JSON_UNQUOTE(JSON_EXTRACT(b.rule_json,'$.word_offsets[last]')) AS UNSIGNED)+1,b.word_count) "
        "<=rf.start_address+rf.requested_count "
        "JOIN rakurs_modbus_poll_runs rp ON rp.id=rf.poll_id AND rp.device_id=rf.device_id "
        "AND rp.slave_id=pm.modbus_address AND rp.transport IN ('gateway','modbus-tcp') "
        "AND rp.status='complete' AND rp.quality='good' AND rp.request_count=rp.response_count "
        "AND rp.response_count>0 AND rp.exception_count=0 "
        "AND rp.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
        "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=rp.id "
        "AND rf.captured_at_utc<=UTC_TIMESTAMP(6) "
        "WHERE b.device_id=m.device_id AND b.signal_id=s.id AND b.enabled=1)) "
        + where + "ORDER BY s.label_uk,s.signal_key LIMIT 500",
        params)
    # The SELECT above admits decoder rows only with matching current binding,
    # physical membership, decoded evidence and a good field sample. Expose
    # this evidence as a JSON boolean; legacy/imported and bad/null rows are
    # not verified. No extra SQL, no inferred wiring or aggregation proof.
    for item in result:
        item["register_verified"] = (
            item.get("ingest_source") == "rakurs_verified_decoder"
            and item.get("quality") == "good"
            and item.get("value_decimal") is not None
        )
    return result


@app.get("/")
def index():
    if "ux" in request.args:
        from urllib.parse import urlencode
        args = [(key, value) for key, value in request.args.items(multi=True) if key != "ux" and not key.startswith("utm_")]
        return redirect(url_for("index") + ("?" + urlencode(args) if args else ""), code=302)
    selected = selected_overview_device_id()
    readings = current_selected_signal_rows(selected,tuple(key for key, _, _ in HOME_METRICS))
    latest = {item["signal_key"]: item for item in readings}
    cards = []
    for key, label, icon in HOME_METRICS:
        item = latest.get(key)
        cards.append({
            "label": label, "icon": icon,
            "value": _display_decimal(item["value_decimal"])
            if item and item["value_decimal"] is not None else "—",
            "unit": (item["unit"] or "") if item else "",
            "quality": item["quality"] if item else None,
        })
    return render_template("index.html", initial_cards=cards)


# Standalone HTML snapshot sourced from the same MySQL device as the overview.
DEYE_SUMMARY = (
    ("pv_power", "Сонячна генерація"),
    ("load_power", "Навантаження"),
    ("grid_power", "Мережа"),
    ("battery_soc", "Заряд АКБ"),
    ("battery_power", "Потужність АКБ"),
    ("inverter_temperature", "Температура інвертора"),
    ("pv_energy_today", "Генерація за добу"),
    ("load_energy_today", "Споживання за добу"),
)


def _display_decimal(value):
    if value is None:
        return "—"
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    return str(value)

@app.get("/deye")
def deye_snapshot():
    device_id = selected_overview_device_id()
    result = current_selected_signal_rows(device_id)
    lookup = {item["signal_key"]: item for item in result}
    summary = [{
        "label": label,
        "value": _display_decimal(lookup[key]["value_decimal"]) if key in lookup else "—",
        "unit": (lookup[key]["unit"] or "") if key in lookup else "",
    } for key, label in DEYE_SUMMARY]
    for item in result:
        item["display_value"] = _display_decimal(item["value_decimal"])
    return render_template(
        "deye_server.html", section="overview", title="Огляд Deye",
        summary=summary, fields=result, count=len(result),
        timestamp=result[0]["observed_at_utc"] if result else None,
    )


@app.get("/deye/modbus")
def deye_modbus_snapshot():
    device_id = selected_overview_device_id()
    result=latest_modbus_fields(device_id if device_id is not None else -1)
    modbus_coverage(result)
    for item in result:
        addresses = json.loads(item["registers_json"] or "[]")
        item["register_display"] = ", ".join(
            f"0x{int(address):04X}" for address in addresses
        ) or "Розрахунковий"
        item["display_value"] = (
            str(item["value_text"]) if item["value_text"] is not None
            else _display_decimal(item["value_decimal"])
        )
    return render_template(
        "deye_server.html", section="modbus", title="Усі параметри Modbus",
        fields=result, count=len(result), summary=[], timestamp=None,
    )

@lru_cache(maxsize=1)
def catalog_data():
    with CATALOG_FILE.open("r", encoding="utf-8") as source:
        return json.load(source)


@app.get("/api/v1/catalog")
def catalog():
    return jsonify(catalog_data())


def collector_health():
    """Distinguish a running probe from decoded, verified system telemetry."""
    try:
        runtime = one(
            "SELECT p.enabled,p.interval_seconds,r.worker_heartbeat_utc,r.last_attempt_utc,"
            "r.last_success_utc,r.last_device_id,r.state,r.last_error,UTC_TIMESTAMP(6) AS db_now_utc "
            "FROM rakurs_poll_settings p LEFT JOIN rakurs_poll_runtime r ON r.id=p.id WHERE p.id=1")
    except pymysql.ProgrammingError as error:
        if not error.args or error.args[0] != 1146:
            raise
        runtime = None
    runtime = runtime or {}
    now = runtime.get("db_now_utc") or datetime.now(timezone.utc).replace(tzinfo=None)
    def age(key):
        stamp = runtime.get(key)
        if not isinstance(stamp, datetime):
            return None
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone(timezone.utc).replace(tzinfo=None)
        return (now-stamp).total_seconds()
    heartbeat, success = age("worker_heartbeat_utc"), age("last_success_utc")
    online = heartbeat is not None and -30 <= heartbeat < 90
    enabled = bool(runtime.get("enabled"))
    interval = int(runtime.get("interval_seconds") or 60)
    active = (enabled and online and runtime.get("state") in ("active","probing") and
              success is not None and -30 <= success <= max(180,2*interval+10))
    return {"enabled":enabled,"worker_online":online,"collector_active":active,
            "interval_seconds":interval,"state":runtime.get("state") or "not_configured",
            "last_attempt_utc":runtime.get("last_attempt_utc"),
            "last_success_utc":runtime.get("last_success_utc"),
            "last_device_id":runtime.get("last_device_id"),
            "worker_heartbeat_utc":runtime.get("worker_heartbeat_utc"),
            "last_error":runtime.get("last_error"),
            "telemetry_decoder_ready":False}



def telemetry_observation_state(now, raw, decoded):
    """Fresh observations are not a claim about process health or all fields."""
    def age(stamp):
        if not isinstance(stamp, datetime):
            return None
        if stamp.tzinfo is not None:
            stamp=stamp.astimezone(timezone.utc).replace(tzinfo=None)
        return (now-stamp).total_seconds()
    r,d=age(raw),age(decoded)
    raw_fresh=r is not None and 0<=r<=120
    decoded_fresh=d is not None and 0<=d<=120
    state=("fresh" if raw_fresh and decoded_fresh else
           "raw_only" if raw_fresh else "decoded_only" if decoded_fresh else
           "invalid_time" if any(v is not None and v<0 for v in (r,d)) else
           "stale" if r is not None or d is not None else "no_data")
    return {"state":state,"raw_fresh":raw_fresh,"decoded_fresh":decoded_fresh,
            "last_raw_utc":raw,"last_decoded_utc":decoded,"threshold_seconds":120}


def telemetry_observations():
    """Bounded physical-slot probes: recent successful wire read and current PV binding.
    PV is a continuously polled sentinel, including a measured zero at night.
    Missing or mismatched evidence must not be replaced by a legacy sample.
    """
    now=datetime.now(timezone.utc).replace(tzinfo=None)
    result=[]
    try:
        devices=parallel_registered_devices()
        for d in devices:
            if not (d.get("member_verified") and d.get("transport_verified")):
                continue
            raw=one("SELECT /*+ MAX_EXECUTION_TIME(700) */ p.observed_at_utc,p.id AS poll_id,p.ingest_source "
                    "FROM rakurs_modbus_poll_runs p "
                    "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                    "WHERE p.device_id=%s AND p.slave_id=%s AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                    "AND p.transport IN ('gateway','modbus-tcp') AND p.status='complete' AND p.quality='good' "
                    "AND p.request_count=p.response_count AND p.response_count>0 AND p.exception_count=0 "
                    "AND p.observed_at_utc >= %s "
                    "ORDER BY p.observed_at_utc DESC,p.id DESC LIMIT 1",
                    (d["id"],d.get("modbus_address"),now-timedelta(minutes=10)))
            decoded=one("SELECT /*+ MAX_EXECUTION_TIME(700) */ m.observed_at_utc,e.poll_id,e.frame_id,p.ingest_source FROM rakurs_signals s "
                "STRAIGHT_JOIN rakurs_samples m FORCE INDEX(PRIMARY) ON m.device_id=%s AND m.signal_id=s.id "
                "STRAIGHT_JOIN rakurs_decoder_bindings b FORCE INDEX(uq_decoder_signal) ON b.device_id=m.device_id AND b.signal_id=s.id "
                "AND b.enabled=1 AND b.serial_number=%s "
                "STRAIGHT_JOIN rakurs_decoded_evidence e ON e.device_id=b.device_id AND e.field_id=b.field_id "
                "AND e.observed_at_utc=m.observed_at_utc AND e.signal_id=s.id AND (e.mapping_revision=b.mapping_revision OR COALESCE(JSON_CONTAINS(b.identity_variants_json,JSON_OBJECT('base_revision',b.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1) "
                "STRAIGHT_JOIN rakurs_modbus_field_samples fs ON fs.device_id=e.device_id AND fs.field_id=e.field_id "
                "AND fs.observed_at_utc=e.observed_at_utc AND fs.quality='good' "
                "AND fs.ingest_source='rakurs_verified_decoder' AND fs.value_decimal IS NOT NULL "
                "STRAIGHT_JOIN rakurs_modbus_poll_runs p ON p.id=e.poll_id AND p.device_id=e.device_id "
                "AND p.slave_id=%s AND p.transport IN ('gateway','modbus-tcp') AND p.quality='good' "
                "AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
                "STRAIGHT_JOIN rakurs_modbus_frames f ON f.id=e.frame_id AND f.poll_id=p.id AND f.device_id=e.device_id "
                "AND f.status='ok' AND f.function_code IN (3,4) "
                "STRAIGHT_JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
                "WHERE s.signal_key='pv_power' AND m.quality='good' AND m.ingest_source='rakurs_verified_decoder' "
                "AND m.value_decimal IS NOT NULL AND m.observed_at_utc >= %s "
                "ORDER BY m.observed_at_utc DESC LIMIT 1",(d["id"],d.get("serial_number"),d.get("modbus_address"),now-timedelta(minutes=10)))
            result.append({"slot_no":d["slot_no"],"device_key":d["device_key"],
                "raw_poll_id":(raw or {}).get("poll_id"),"raw_source":(raw or {}).get("ingest_source"),
                "decoded_poll_id":(decoded or {}).get("poll_id"),"decoded_frame_id":(decoded or {}).get("frame_id"),
                "decoded_raw_source":(decoded or {}).get("ingest_source"),
                **telemetry_observation_state(datetime.now(timezone.utc).replace(tzinfo=None),(raw or {}).get("observed_at_utc"),(decoded or {}).get("observed_at_utc"))})
    except (pymysql.MySQLError, KeyError, TypeError):
        LOGGER.warning("Telemetry observation probe unavailable",exc_info=True)
        return {"state":"unavailable","devices":[],"decoder_ready":False,"live_ready":False}
    slots={d["slot_no"] for d in result if d["state"]=="fresh"}
    decoded_slots={d["slot_no"] for d in result if d["decoded_fresh"]}
    return {"state":"fresh" if slots=={1,2} else "partial" if slots or decoded_slots else
            "raw_only" if any(d["raw_fresh"] for d in result) else "stale_or_unknown",
            "devices":result,"decoder_ready":decoded_slots=={1,2},"live_ready":slots=={1,2},
            "sentinel":"pv_power","lookback_seconds":600}


def status_inventory():
    devices = one("SELECT COUNT(*) AS n FROM rakurs_devices")
    signals = one(
        "SELECT COUNT(DISTINCT signal_id) AS n FROM rakurs_samples"
    )
    sample = one("SELECT 1 AS n FROM rakurs_samples LIMIT 1")
    return (devices, signals, sample)


@app.get("/api/v1/status")
def status():
    devices, signals, sample = cached_read(
        ("status_inventory",), read_cache_ttl("RAKURS_STATUS_CACHE_SECONDS", 5),
        status_inventory)
    total_signals = signals["n"] if signals else 0
    # Always check live collector health, even on an inventory cache hit.
    collector = collector_health()
    observation = telemetry_observations()
    collector["telemetry_decoder_ready"]=observation["decoder_ready"]
    return jsonify({
        "data_source": "mysql", "mode": "real", "database": SCHEMA,
        "mysql_host": HOST,
        "registered_devices": devices["n"] if devices else 0,
        # Legacy aliases describe stored inventory only, not physical verification.
        "verified_signals": total_signals,
        "displayed_signals": total_signals,
        "has_real_samples": bool(sample),
        "has_stored_samples": bool(sample),
        "stored_signal_count": total_signals,
        # The current archive mixes unverified sources; raw probes are not decoded ingest.
        "stored_samples_provenance_verified": False,
        "live_telemetry_ready": observation["live_ready"],
        "telemetry_observation":serialize(observation),
        "collector_active": collector["collector_active"],
        "collector": serialize(collector), "physical_topology_verified": False,
        "register_semantics_verified": False,
        "home_assistant_dependency": False,
        "mysql_transport": mysql_transport_state(),
    })


def signal_catalog_rows(legacy=False):
    # V76: measured scalar existence probe avoids the costly semi-join plan.
    predicate = ("EXISTS (SELECT 1 FROM rakurs_samples AS m WHERE m.signal_id=s.id)"
                 if legacy else
                 "(SELECT 1 FROM rakurs_samples AS m WHERE m.signal_id=s.id LIMIT 1)=1")
    return rows("SELECT DISTINCT s.signal_key,s.label_uk,s.unit "
                "FROM rakurs_signals AS s WHERE " + predicate +
                " ORDER BY s.label_uk,s.signal_key,s.unit LIMIT 500")


@app.get("/api/v1/signals")
def signals():
    return jsonify({"data_source": "mysql", "signals": serialize(signal_catalog_rows())})


@app.get("/api/v1/parallel/comparison")
def parallel_comparison():
    devices = parallel_registered_devices()
    empty = {"frames": [], "peak": None, "start": None, "end": None}
    if not devices:
        return jsonify(empty)
    ids = [d["id"] for d in devices]
    keys = ("inverter_temperature", "output_power", "pv_power")
    filters = (" FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
               "WHERE m.device_id IN (" + ",".join(["%s"]*len(ids)) + ") "
               "AND s.signal_key IN (%s,%s,%s) AND m.value_decimal IS NOT NULL "
               "AND ((s.signal_key='inverter_temperature' AND s.unit IN ('°C','°С')) "
               "OR (s.signal_key<>'inverter_temperature' AND s.unit IN ('кВт','kW'))) ")
    args = tuple(ids) + keys
    # Explicit windows already define the end. Preserve the default latest
    # anchor only when no window was supplied; never scan the full archive
    # before a bounded read whose end is known.
    explicit = bool(request.args.get("start") or request.args.get("end"))
    if explicit:
        start, end = checked_utc("start"), checked_utc("end")
        if not 0 < (end-start).total_seconds() <= 86400:
            abort(400, description="Порівняння інверторів: період до 24 годин")
    else:
        end = one("SELECT MAX(m.observed_at_utc) AS t" + filters, args)["t"]
        if end is None:
            return jsonify(empty)
        start = end - timedelta(hours=24)
    samples = rows("SELECT m.observed_at_utc AS t,m.device_id,s.signal_key,m.value_decimal AS v" +
                   filters + "AND m.observed_at_utc BETWEEN %s AND %s ORDER BY m.observed_at_utc",
                   args + (start, end))
    if explicit and not samples and not one("SELECT 1 AS present" + filters + "LIMIT 1", args):
        return jsonify(empty)
    slots = {d["id"]: int(d["slot_no"]) for d in devices}
    frames, conflicts = {}, set()
    for row in samples:
        slot=slots.get(row["device_id"])
        key=row["signal_key"]
        if slot not in (1,2) or key not in keys:
            continue
        value=inverter_sample_value(key,"°C" if key=="inverter_temperature" else "кВт",row["v"])
        if value is not None:
            insert_exact_sample(frames,conflicts,row["t"],slot,key,value)
    from .temporal_alignment import inverter_comparison_preview
    preview=inverter_comparison_preview(frames,keys)
    return jsonify(serialize({"start":start,"end":end,**preview}))



# Sample statistics deliberately not integrated over time. Only exact timestamps
# enter comparisons; no inferred DC/AC efficiency or string-fault diagnosis.
INVERTER_ANALYTICS_KEYS=("pv_power","output_power","inverter_temperature",
    *(f"pv{n}_{field}" for n in (1,2) for field in ("power","voltage","current")))
# Fast paired polling increases daily volume. Retain a hard limit+1
# sentinel; never publish a truncated report as a complete day.
INVERTER_ANALYTICS_LIMIT=200000

def inverter_sample_value(key,unit,value):
    units={"power":{"кВт","kW"},"voltage":{"В","V"},"current":{"А","A"},
           "temperature":{"°C","°С"}}
    if unit not in units[key.rsplit("_",1)[-1]] or value is None:
        return None
    try:v=Decimal(str(value))
    except (ValueError,ArithmeticError):return None
    if not v.is_finite() or (key.startswith("pv") and v<0):
        return None
    return v


def inverter_sample_statistics(points):
    if not points:
        return {"count":0,"mean":None,"min":None,"max":None,"max_at":None}
    peak=max(points,key=lambda p:p[1])
    return {"count":len(points),"mean":sum(v for _,v in points)/len(points),
            "min":min(v for _,v in points),"max":peak[1],"max_at":peak[0]}


def insert_exact_sample(frames, conflicts, stamp, slot, key, value):
    """Collapse identical reports; exclude contradictory readings at one instant."""
    identity=(stamp,slot,key)
    if identity in conflicts:
        return False
    frame=frames.setdefault(stamp,{})
    channel=(slot,key)
    if channel in frame and frame[channel]!=value:
        del frame[channel]
        if not frame:
            del frames[stamp]
        conflicts.add(identity)
        return True
    frame[channel]=value
    return False


def inverter_analytics_report(samples,devices,start,end,aligned=False):
    slots={d["id"]:int(d["slot_no"]) for d in devices}
    frames={}
    conflicts=set()
    invalid=0
    for row in samples:
        stamp=row["t"]
        slot=slots.get(row["device_id"])
        key=row["signal_key"]
        if slot is None or key not in INVERTER_ANALYTICS_KEYS or not start<=stamp<end:
            continue
        value=inverter_sample_value(key,row["unit"],row["v"])
        if value is None:
            invalid+=1
        else:
            insert_exact_sample(frames,conflicts,stamp,slot,key,value)
    ordered_frames=sorted(frames.items())
    # Index each channel once after conflict resolution. Preserve ascending
    # time order, including first maximum tie and Decimal summation order.
    series={}
    for t,frame in ordered_frames:
        for channel,value in frame.items():
            series.setdefault(channel,[]).append((t,value))
    def channel_points(slot,key):
        return series.get((slot,key),[])
    comparisons={}
    for key in INVERTER_ANALYTICS_KEYS:
        pairs=[(t,a,frames[t][(2,key)]) for t,a in channel_points(1,key) if (2,key) in frames[t]]
        comparisons[key]={"slot1":inverter_sample_statistics([(t,a) for t,a,b in pairs]),
                          "slot2":inverter_sample_statistics([(t,b) for t,a,b in pairs]),
                          "absolute_difference":inverter_sample_statistics([(t,abs(a-b)) for t,a,b in pairs])}
    aligned_comparisons={}
    if aligned:
        from .temporal_alignment import mutual_pairs,MAX_PAIR_SKEW_SECONDS,TEMPERATURE_PAIR_SKEW_SECONDS
        for key in INVERTER_ANALYTICS_KEYS:
            left,right=channel_points(1,key),channel_points(2,key)
            slow=key=="inverter_temperature"
            pairs=mutual_pairs(left,right,TEMPERATURE_PAIR_SKEW_SECONDS if slow else MAX_PAIR_SKEW_SECONDS,slow_temperature=slow)
            n1,n2=len(left),len(right)
            aligned_comparisons[key]={
                "slot1":inverter_sample_statistics([(t,a) for t,a,u,b in pairs]),
                "slot2":inverter_sample_statistics([(u,b) for t,a,u,b in pairs]),
                "absolute_difference":inverter_sample_statistics([(max(t,u),abs(a-b)) for t,a,u,b in pairs]),
                "matched_pairs":len(pairs),"slot1_samples":n1,"slot2_samples":n2,
                "unmatched_slot1":n1-len(pairs),"unmatched_slot2":n2-len(pairs),
                "max_skew_seconds":max((abs((t-u).total_seconds()) for t,a,u,b in pairs),default=None),
                "allowed_skew_seconds":TEMPERATURE_PAIR_SKEW_SECONDS if key=="inverter_temperature" else MAX_PAIR_SKEW_SECONDS}
    inverters=[]
    for d in sorted(devices,key=lambda d:d["slot_no"]):
        slot=int(d["slot_no"])
        def points(key):
            return channel_points(slot,key)
        trackers=[]
        for n in (1,2):
            prefix=f"pv{n}_"
            voltage_key,current_key=(slot,prefix+"voltage"),(slot,prefix+"current")
            triplets=[(t,p,frames[t][voltage_key],frames[t][current_key])
                      for t,p in points(prefix+"power") if voltage_key in frames[t] and current_key in frames[t]]
            residual=[(t,p-v*i/1000) for t,p,v,i in triplets]
            active=[(t,p-v*i/1000) for t,p,v,i in triplets if p>=Decimal("0.1") and v>0 and i>0]
            trackers.append({"mppt":n,"power":inverter_sample_statistics(points(prefix+"power")),
                "voltage":inverter_sample_statistics(points(prefix+"voltage")),"current":inverter_sample_statistics(points(prefix+"current")),
                "aligned_triplets":len(triplets),"active_triplets":len(active),
                "zero_power_samples":sum(v==0 for _,v in points(prefix+"power")),
                "power_minus_vi_kw":inverter_sample_statistics(residual),
                "active_absolute_residual_kw":inverter_sample_statistics([(t,abs(v)) for t,v in active])})
        pv_parts=[(t,p-frames[t][(slot,"pv1_power")]-frames[t][(slot,"pv2_power")]) for t,p in points("pv_power")
                  if (slot,"pv1_power") in frames[t] and (slot,"pv2_power") in frames[t]]
        simultaneous=sum((slot,"output_power") in frames[t] for t,_ in points("pv_power"))
        inverters.append({"slot":slot,"device_key":d["device_key"],"trackers":trackers,
                          "pv":inverter_sample_statistics(points("pv_power")),
                          "ac_output":inverter_sample_statistics(points("output_power")),
                          "temperature":inverter_sample_statistics(points("inverter_temperature")),
                          "pv_minus_mppt_sum_kw":inverter_sample_statistics(pv_parts),
                          "simultaneous_pv_ac_samples":simultaneous})
    return {"state":"available" if frames else "no_data","start":start,"end":end,
            "frame_count":len(frames),"invalid_samples":invalid,"conflicting_samples":len(conflicts),
            "inverters":inverters,"comparisons":comparisons,
            "active_power_floor_kw":Decimal("0.1"),"method":"exact_timestamp_unweighted_sample_statistics",
            "efficiency_verified":False,"physical_topology_verified":False,
            **({"aligned_comparisons":aligned_comparisons,
                "comparison_method":"mutual_nearest_unique_signal_tolerance_unweighted_v2",
                "comparison_physical_simultaneity_verified":False} if aligned else {})}


def analytics_sample_rows(devices,keys,start,end,legacy=False,v74=False,packed=False):
    """Bounded exact samples, no lossy downsampling or cross-device merging."""
    if not devices:return []
    ids=tuple(d["id"] for d in devices)
    keys=tuple(keys)
    if not keys:return []
    if len(ids)>2 or len(set(ids))!=len(ids):raise ValueError("Expected distinct registered Deye slots")
    marks=",".join(["%s"]*len(keys))
    # Keep rejected rows in the input count, with a null numeric value.
    # Both reports already count invalid values and never use them in
    # their statistics or consistency comparisons. Legacy good rows retain
    # their archive semantics; this is not a physical provenance upgrade.
    fields=("SELECT m.device_id,s.signal_key,s.unit,m.observed_at_utc AS t,"
            "CASE WHEN m.quality='good' THEN m.value_decimal ELSE NULL END AS v ")
    if legacy:
        return rows(fields+"FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m ON m.signal_id=s.id "
                    "WHERE m.device_id IN ("+",".join(["%s"]*len(ids))+") "
                    "AND s.signal_key IN ("+marks+") AND m.observed_at_utc>=%s AND m.observed_at_utc<%s "
                    "ORDER BY m.observed_at_utc LIMIT %s",ids+keys+(start,end,INVERTER_ANALYTICS_LIMIT+1))
    if packed and not v74:
        # Lossless transport: bounded source rows, decimal text and original
        # UTC microseconds. No GROUP BY of sample timestamps or arithmetic.
        groups=rows(
            "SELECT device_id,signal_key,unit,COUNT(*) AS sample_count,"
            "JSON_ARRAYAGG(JSON_ARRAY(CAST(t AS CHAR),CAST(v AS CHAR))) AS samples_json "
            "FROM ("+fields+"FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY) "
            "ON m.signal_id=s.id WHERE m.device_id IN ("+",".join(["%s"]*len(ids))+") "
            "AND s.signal_key IN ("+marks+") AND m.observed_at_utc>=%s AND m.observed_at_utc<%s LIMIT %s"
            ") AS bounded GROUP BY device_id,signal_key,unit",
            ids+keys+(start,end,INVERTER_ANALYTICS_LIMIT+1))
        count=sum(r["sample_count"] for r in groups)
        if count>INVERTER_ANALYTICS_LIMIT:
            return [None]*(INVERTER_ANALYTICS_LIMIT+1)
        result=[]
        for group in groups:
            values=json.loads(group["samples_json"])
            if len(values)!=group["sample_count"]:
                raise ValueError("Packed analytics sample count mismatch")
            for stamp,value in values:
                result.append({"device_id":group["device_id"],"signal_key":group["signal_key"],
                               "unit":group["unit"],"t":datetime.fromisoformat(stamp),
                               "v":Decimal(value) if value is not None else None})
        result.sort(key=lambda r:r["t"])
        return result
    # V75: a single bounded IN query avoids UNION materialization and SQL
    # sorting. A limit+1 response remains a sentinel, never a partial report.
    if not v74:
        result=rows(fields+"FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m ON m.signal_id=s.id "
                    "WHERE m.device_id IN ("+",".join(["%s"]*len(ids))+") "
                    "AND s.signal_key IN ("+marks+") AND m.observed_at_utc>=%s AND m.observed_at_utc<%s LIMIT %s",
                    ids+keys+(start,end,INVERTER_ANALYTICS_LIMIT+1))
        if len(result)<=INVERTER_ANALYTICS_LIMIT:
            result.sort(key=lambda r:r["t"])
        return result
    # Retain the V74 implementation for exact parity and measured comparisons.
    # Equality on device_id and signal_id enables an indexed range per branch.
    # Do not sort a potentially over-limit result in SQL: over-limit responses
    # are rejected, never interpreted as a partial or complete measurement set.
    query=fields+"FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m ON m.device_id=%s AND m.signal_id=s.id "
    query+="AND m.observed_at_utc>=%s AND m.observed_at_utc<%s WHERE s.signal_key IN ("+marks+") LIMIT %s"
    limit=INVERTER_ANALYTICS_LIMIT+1
    params=tuple(v for device_id in ids for v in (device_id,start,end,*keys,limit))
    # Keep the outer cap on the combined result and bound each branch.
    if len(ids)==1:
        result=rows(query,params)
    else:
        result=rows("SELECT * FROM ("+" UNION ALL ".join("("+query+")" for _ in ids)+") AS bounded LIMIT %s",params+(limit,))
    if len(result)<=INVERTER_ANALYTICS_LIMIT:
        result.sort(key=lambda r:r["t"])
    return result


def materialized_daily_report(kind,day,devices=None):
    """Optional bounded derived report cache; live DB identity is mandatory."""
    if app.testing or request.args.get("fresh")=="1":
        return None
    from . import daily_report_cache as cache
    path=cache.configured_path()
    if path is None or not path.is_file():
        return None
    if devices is None:
        devices=parallel_registered_devices()
    report=cache.read_report(path,kind,day,devices,profile_bounds(day,"day"))
    if report is not None:
        g.read_cache_state="materialized_daily_report"
    return report


@app.get("/api/v1/parallel/inverter-analytics")
def inverter_analytics():
    day=request.args.get("date","")
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}",day):
            raise ValueError("date")
        selected=datetime.strptime(day,"%Y-%m-%d")
        if not 2000<=selected.year<=2100:raise ValueError("year")
    except ValueError:
        abort(400,description="Некоректна дата")
    buckets=profile_bounds(selected,"day")
    start,end=buckets[0][0],buckets[-1][1]
    devices=parallel_registered_devices()
    aligned=request.args.get("alignment")=="bounded-v1"
    if not devices:return jsonify(serialize(inverter_analytics_report([],[],start,end,aligned=aligned)))
    if aligned:
        cached=materialized_daily_report("inverter",selected,devices)
        if cached is not None:return jsonify(cached)
    # V74 uses an equality range per device and signal. Production parity and
    # latency measurements favor it over the packed JSON aggregate.
    samples=timed_stage("samples",analytics_sample_rows,devices,INVERTER_ANALYTICS_KEYS,start,end,False,True,False)
    if len(samples)>INVERTER_ANALYTICS_LIMIT:
        return jsonify({"state":"sample_limit","limit":INVERTER_ANALYTICS_LIMIT,"inverters":[],"comparisons":{}})
    report=timed_stage("report",inverter_analytics_report,samples,devices,start,end,aligned=aligned)
    return timed_stage("encoding",lambda:jsonify(serialize(report)))


LOAD_KEYS = ("load_power", "load_consumption_l1_power", "load_consumption_l2_power", "load_consumption_l3_power")


@app.get("/api/v1/load/profile")
def load_profile():
    try:
        day = datetime.strptime(request.args.get("day", ""), "%Y-%m-%d")
    except ValueError:
        abort(400, description="Оберіть добу")
    zone = ZoneInfo("Europe/Kyiv")

    def utc_start(local_day):
        return local_day.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)

    start, end = utc_start(day), utc_start(day + timedelta(days=1))
    if request.args.get("net")=="1":
        if request.args.get("device"):
            abort(400,description="Спільний профіль без вибору окремого пристрою")
        from .common_load_profile import load_profile as common_profile, METHOD
        try:
            grid_only=request.args.get("grid_state")=="only"
            devices=parallel_registered_devices()
            if grid_only:
                report=timed_stage("load_grid_state",cached_grid_report,
                    "verified_grid_state",day.date(),devices,
                    lambda:common_profile(open_db,devices,day.date(),grid_state=True))
            else:
                report=timed_stage("load_profile",common_profile,open_db,devices,day.date())
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
            LOGGER.warning("Common load profile unavailable")
            if request.args.get("grid_state")=="only":
                from .common_load_profile import GRID_STATE_METHOD
                return jsonify({"method":GRID_STATE_METHOD,"state":"unavailable","reason":"archive_read_or_budget_unavailable"})
            report={"state":"unavailable","reason":"archive_read_or_budget_unavailable",
                    "start":start,"end":end,"method":METHOD,"scope":"common_eight_stream_estimate",
                    "estimated":True,"aggregation_verified":False,"frames":[],"hours":[],"band":[],
                    "days":[(day-timedelta(days=n)).date().isoformat() for n in range(6,-1,-1)]}
        if grid_only and g.get("read_cache_state")!="hit":
            perf=report.get("archive_performance") or {}
            timings=g.setdefault("analytics_timings",{})
            for label,key in (("grid_history","history_ms"),("grid_evidence","evidence_ms"),
                              ("grid_classify","classification_ms")):
                value=perf.get(key)
                if isinstance(value,(int,float)) and value>=0:
                    timings[label]=value
        return jsonify(serialize(report))
    days = [(day - timedelta(days=n)).date().isoformat() for n in range(6, -1, -1)]
    result = {"start": start, "end": end, "days": days, "hours": [], "band": [], "frames": []}
    devices = parallel_registered_devices()
    if not devices:
        return jsonify(serialize(result))
    device = devices[0]["id"]
    source = (" FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
              "WHERE m.device_id=%s AND m.observed_at_utc >= %s AND m.observed_at_utc < %s "
              "AND s.unit IN ('кВт','kW') AND m.quality='good' AND m.value_decimal IS NOT NULL ")
    hourly = rows("SELECT DATE(m.observed_at_utc) AS d,HOUR(m.observed_at_utc) AS h,"
                  "MAX(m.value_decimal) AS peak,AVG(m.value_decimal) AS avg_kw" + source +
                  "AND s.signal_key='load_power' GROUP BY DATE(m.observed_at_utc),HOUR(m.observed_at_utc)",
                  (device, utc_start(day - timedelta(days=28)), end))
    maxima, references = {}, {}
    for row in hourly:
        stamp = datetime.combine(row["d"], datetime.min.time()).replace(hour=row["h"], tzinfo=timezone.utc)
        local = stamp.astimezone(zone)
        key = local.date().isoformat(), local.hour
        if key[0] in days:
            maxima[key] = max(maxima.get(key, row["peak"]), row["peak"])
        if local.date() < day.date() and (local.weekday() < 5) == (day.weekday() < 5):
            references.setdefault(local.hour, {}).setdefault(local.date(), []).append(float(row["avg_kw"]))
    result["hours"] = [dict(day=d, hour=h, peak=v) for (d, h), v in sorted(maxima.items())]
    hour = start
    while hour < end:
        h = hour.replace(tzinfo=timezone.utc).astimezone(zone).hour
        values = sorted(sum(v)/len(v) for v in references.get(h, {}).values())
        if len(values) >= 3:
            from statistics import quantiles
            q1, _, q3 = quantiles(values, method="inclusive")
            result["band"].append(dict(start=hour, end=hour+timedelta(hours=1), low=q1, high=q3))
        hour += timedelta(hours=1)
    columns = ",".join("MAX(CASE WHEN s.signal_key=%s THEN m.value_decimal END) AS v"+str(i)
                       for i in range(len(LOAD_KEYS)))
    frames = rows("SELECT m.observed_at_utc AS t," + columns + source +
                  "AND s.signal_key IN (%s,%s,%s,%s) GROUP BY m.observed_at_utc "
                  "HAVING v0 IS NOT NULL ORDER BY m.observed_at_utc",
                  LOAD_KEYS + (device, start, end) + LOAD_KEYS)
    # Preserve the actual timestamp and phase readings of every retained extremum.
    buckets = {}
    for row in frames:
        bucket = row["t"].replace(second=0, microsecond=0)
        buckets.setdefault(bucket, []).append(row)
    for group in buckets.values():
        chosen = [group[0], min(group, key=lambda r:r["v0"]), max(group, key=lambda r:r["v0"]), group[-1]]
        for t, row in sorted({r["t"]:r for r in chosen}.items()):
            result["frames"].append(dict(t=t, v=[row["v"+str(i)] for i in range(4)]))
    return jsonify(serialize(result))


GRID_ANALYSIS_SIGNALS = (
    ("grid_l1_voltage", "В", "V"), ("grid_l2_voltage", "В", "V"),
    ("grid_l3_voltage", "В", "V"), ("grid_frequency", "Гц", "Hz"),
    ("load_power", "кВт", "kW"), ("battery_power", "кВт", "kW"),
)
# The overview uses these same real grid voltage channels, never GEN or UPS
# voltage and never a power-derived presence indication.
OVERVIEW_GRID_KEYS = tuple(key for key, _, _ in GRID_ANALYSIS_SIGNALS[:4])


@app.get("/api/v1/load/phase-history")
def load_phase_history():
    from .common_load_profile import read_phase_history,LOAD_PHASE_METHOD
    lo,hi=checked_utc("start"),checked_utc("end")
    if not lo<hi<=lo+timedelta(hours=1) or lo.minute%5 or lo.second or lo.microsecond or hi.minute%5 or hi.second or hi.microsecond:
        abort(400,description="Оберіть UTC5 інтервал до однієї години")
    try:
        report=read_phase_history(open_db,parallel_registered_devices(),lo,hi)
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError) as exc:
        LOGGER.warning("Load phase history unavailable: %s",type(exc).__name__)
        report={"method":LOAD_PHASE_METHOD,"state":"unavailable","reason":"archive_read_or_evidence_error",
                "start":lo,"end":hi,"buckets":[],"aggregation_verified":False}
    return jsonify(serialize(report))


@app.get("/api/v1/load/phase-frame")
def load_phase_frame():
    from .common_load_profile import load_comparison_report,read_load_interval_comparison
    try:
        def utc(name):
            value=request.args.get(name,"")
            if len(value)>40 or not value.endswith("Z"):
                raise ValueError("UTC required")
            return datetime.fromisoformat(value[:-1]+"+00:00").astimezone(timezone.utc).replace(tzinfo=None)
        lo,hi=utc("start"),utc("end")
        if hi-lo!=timedelta(minutes=5) or lo.minute%5 or lo.second or lo.microsecond or hi>datetime.now(timezone.utc).replace(tzinfo=None) or lo.year<2000:
            raise ValueError("Invalid interval")
    except (ValueError,OverflowError):
        abort(400,description="Оберіть завершений п’ятихвилинний інтервал UTC")
    try:
        report=read_load_interval_comparison(rows,parallel_registered_devices(),lo,hi)
    except pymysql.MySQLError:
        LOGGER.warning("Load phase frame unavailable")
        report=load_comparison_report({"state":"database_read_unavailable"},lo,hi)
    return jsonify(serialize(report))


@app.get("/api/v1/grid/ct-evidence")
def grid_ct_evidence():
    from .common_load_profile import read_ct_signed,zero_export_setting,CT_METHOD
    from .paired_snapshot import physical_pair
    try:
        day=datetime.strptime(request.args.get("day",""),"%Y-%m-%d")
        window=request.args.get("window","0")
        if window not in ("0","1","2","3") or not 2000<=day.year<=2100:
            raise ValueError("window")
    except ValueError:
        abort(400,description="Оберіть добу та шестигодинний інтервал")
    zone=ZoneInfo("Europe/Kyiv")
    lo,hi=((day+timedelta(hours=h)).replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
           for h in (6*int(window),6*(int(window)+1)))
    devices=parallel_registered_devices()
    pair=physical_pair(devices)
    result={"method":CT_METHOD,"state":"unavailable","reason":"pair_unverified",
            "source_slot":1,"physical_direction_verified":False,"continuous_compliance_established":False}
    settings=[zero_export_setting([],slot) for slot in (1,2)]
    if pair is not None:
        try:
            result=read_ct_signed(open_db,devices,lo,hi)
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError) as exc:
            errno=exc.args[0] if isinstance(exc,pymysql.MySQLError) and exc.args and isinstance(exc.args[0],int) else None
            result["reason"]="sql_timeout" if errno in (3024,1317) else "query_budget" if isinstance(exc,TimeoutError) else "archive_read_or_evidence_error"
            LOGGER.warning("CT evidence unavailable: %s type=%s errno=%s",result["reason"],type(exc).__name__,errno)
        for index,slot in enumerate((1,2)):
            try:
                settings[index]=zero_export_setting(latest_modbus_fields(pair[slot]["id"],field_key="p3_0023"),slot)
            except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError) as exc:
                LOGGER.warning("Zero Export setpoint unavailable: %s",type(exc).__name__)
    return jsonify(serialize({**result,"settings":settings,"settings_scope":"latest_observed_not_historical",
                             "mode_verified":False,"selected_day":day.date().isoformat(),"window":int(window)}))


@app.get("/api/v1/grid/day")
def grid_day():
    try:
        day = datetime.strptime(request.args.get("day", ""), "%Y-%m-%d")
        if not 2000<=day.year<=2100:
            raise ValueError
    except ValueError:
        abort(400, description="Оберіть добу")
    zone = ZoneInfo("Europe/Kyiv")
    start, end = (d.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
                  for d in (day, day+timedelta(days=1)))
    devices = parallel_registered_devices()
    slot=request.args.get("slot","1")
    if slot not in ("1","2"):
        abort(400,description="Некоректне джерело напруги")
    device=next((d for d in devices if str(d["slot_no"])==slot),None)
    result = {"start":start, "end":end, "frames":[], "plot":[], "gaps":[], "peak":None,
              "slot_no":int(slot),"device_key":device["device_key"] if device else None}
    if not device:
        return jsonify(serialize(result))
    if request.args.get("method") == "verified-v1":
        from .archive_integrity import channel_day
        try:
            def read_verified():
                report = channel_day(conn(),devices,day.date(),grid_slot=int(slot))
                frames = report.pop("records",[])
                result.update(report)
                result.update(data_source="mysql", cutoff=result["end"], end=end)
                return grid_plot(result,frames)
            return jsonify(serialize(cached_grid_report("verified_grid_day",
                day.date(),devices,read_verified,slot=int(slot))))
        except (pymysql.MySQLError,TimeoutError,ValueError,TypeError,KeyError,ArithmeticError):
            LOGGER.warning("Verified phase archive unavailable")
            return jsonify({"state":"unavailable","slot_no":int(slot)})
    else:
        result["scope"]="legacy_signal_archive"
        # A row is one exact UTC timestamp. Each value keeps its physical unit.
        columns = ",".join("MAX(CASE WHEN s.signal_key=%s AND s.unit IN (%s,%s) "
                           "THEN m.value_decimal END) AS v"+str(i) for i in range(6))
        keys = tuple(entry[0] for entry in GRID_ANALYSIS_SIGNALS)
        frames = rows("SELECT m.observed_at_utc AS t,"+columns+
                      " FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
                      "WHERE m.device_id=%s AND m.observed_at_utc >= %s AND m.observed_at_utc < %s "
                      "AND s.signal_key IN (%s,%s,%s,%s,%s,%s) AND m.quality='good' AND m.value_decimal IS NOT NULL "
                      "GROUP BY m.observed_at_utc HAVING v0 IS NOT NULL OR v1 IS NOT NULL OR v2 IS NOT NULL "
                      "ORDER BY m.observed_at_utc",
                      tuple(v for entry in GRID_ANALYSIS_SIGNALS for v in entry)+(device["id"],start,end)+keys)
    return jsonify(serialize(grid_plot(result, frames)))


def grid_plot(result, frames):
    verified = result.get("scope")=="grid_wide_frame_v1"
    if not frames:
        return result
    intervals = sorted((b["t"]-a["t"]).total_seconds() for a,b in zip(frames,frames[1:]))
    cadence = intervals[(len(intervals)-1)//2] if intervals else None
    threshold = 45 if verified else 2.5*cadence if cadence else None
    breaks = [set() for _ in frames]
    chosen = {0,len(frames)-1}
    gaps = []
    prev = [None]*3
    best = peak = None
    last_valid = None
    for i,row in enumerate(frames):
        volts = [row["v"+str(k)] for k in range(3)]
        if any(v is not None for v in volts):
            if last_valid is not None and (i!=last_valid+1 or
                    (threshold and (row["t"]-frames[last_valid]["t"]).total_seconds()>threshold)):
                gaps.append([last_valid,i])
                chosen.update([last_valid,i])
            last_valid=i
        for k,value in enumerate(volts):
            if value is None:
                continue
            j = prev[k]
            if j is not None and (i!=j+1 or (threshold and (row["t"]-frames[j]["t"]).total_seconds()>threshold)):
                breaks[i].add(k)
                chosen.update([j,i])
            prev[k]=i
        if None not in volts:
            spread=max(volts)-min(volts)
            if best is None or spread>best:
                best,peak=spread,i
    if last_valid is None:
        return result
    # Keep extrema, gap boundaries and the true daily peak before reducing the plot.
    if len(frames)<=960:
        chosen.update(range(len(frames)))
    else:
        size=(len(frames)+119)//120
        for lo in range(0,len(frames),size):
            hi=min(lo+size,len(frames))
            chosen.update((lo,hi-1))
            for k in range(3):
                key="v"+str(k)
                valid=[i for i in range(lo,hi) if frames[i][key] is not None]
                if valid:
                    chosen.update((min(valid,key=lambda i:frames[i][key]),max(valid,key=lambda i:frames[i][key])))
    if peak is not None:
        chosen.add(peak)
    needed=sorted({j for i in chosen for j in (i-1,i,i+1) if 0<=j<len(frames)})
    mapping={source:i for i,source in enumerate(needed)}
    result.update(frames=[{"t":frames[i]["t"],"v":[frames[i]["v"+str(k)] for k in range(6)],
                           "breaks":sorted(breaks[i]),**({"frame_id":frames[i]["frame_id"],
                           "voltage_state":frames[i]["voltage_state"]} if verified else {})} for i in needed],
                  plot=[mapping[i] for i in sorted(chosen)],
                  gaps=[[mapping[a],mapping[b]] for a,b in gaps],
                  peak=mapping[peak] if peak is not None else None)
    return result


CELL_FRAME_PATTERN = r"^bms_([1-9]|1[0-9]|20)_((min|max)_cell_voltage|cell_([1-9]|[1-5][0-9]|6[0-4])_voltage)$"


# Catalog group numbers are not physical battery identifiers.
MODULE_FIELDS={
    "voltage":("V","В"),"current":("A","А"),"temperature":("°C",),
    "capacity":("А·год","Ah"),"soh":("%",),"cycles":("",),
    "alarm":("",),"fault":("",),"min_cell_voltage":("В","V","мВ","mV"),
    "max_cell_voltage":("В","V","мВ","mV"),
}
CELL_KEY=r"cell_([1-9]|[1-5][0-9]|6[0-4])_voltage"
MODULE_KEY=r"^bms_([1-9]|1[0-9]|20)_("+"|".join(MODULE_FIELDS)+"|"+CELL_KEY+r")$"


def bms_archive_master():
    from .paired_snapshot import physical_pair
    pair=physical_pair(parallel_registered_devices())
    if not pair:
        abort(409,description="Не підтверджено джерело архіву BMS")
    if "device" in request.args and request.args.getlist("device")!=[pair[1]["device_key"]]:
        abort(400,description="Спільна BMS доступна лише через Deye №1")
    return pair[1]


def module_sample_issue(row):
    key=row["signal_key"]
    if not re.fullmatch(MODULE_KEY,key):
        return "key"
    if row.get("quality")!="good":
        return "quality"
    if not isinstance(row.get("observed_at_utc"),datetime):
        return "timestamp"
    name=key.split("_",2)[2]
    if row.get("unit") not in MODULE_FIELDS.get(name,MODULE_FIELDS["min_cell_voltage"]):
        return "unit"
    value=row.get("value_decimal")
    if not isinstance(value,Decimal) or not value.is_finite():
        return "numeric"
    if name=="soh" and not 0<=value<=100:
        return "range"
    if name in ("cycles","alarm","fault") and (value<0 or value!=value.to_integral_value()):
        return "range"
    if (name.endswith("voltage") or name=="capacity") and value<0:
        return "range"
    return None


@app.get("/api/v1/bms/history")
def battery_history():
    master=bms_archive_master()
    device_id=master["id"]
    scope=dict(source_slot=1,device_key=master["device_key"],module_identity_verified=False)
    # Convert each original unit before comparing synchronous values.
    criteria = (" FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
                "WHERE m.device_id=%s AND REGEXP_LIKE(s.signal_key,%s,'c') "
                "AND BINARY s.unit IN ('В','V','мВ','mV') AND m.quality='good' AND m.value_decimal>=0 ")
    scale = "m.value_decimal * CASE WHEN s.unit IN ('В','V') THEN 1000 ELSE 1 END"
    if request.args.get("at"):
        stamp = checked_utc("at")
        records = rows("SELECT s.signal_key," + scale + " AS mv" + criteria +
                       "AND m.observed_at_utc=%s", (device_id, CELL_FRAME_PATTERN, stamp))
        modules = {}
        for record in records:
            _, module, key = record["signal_key"].split("_", 2)
            modules.setdefault(module, {})[key] = record["mv"]
        return jsonify(serialize({**scope,"at": stamp, "modules": modules}))
    start, end = checked_utc("start"), checked_utc("end")
    if not 0 < (end-start).total_seconds() <= 25*3600:
        abort(400, description="Оберіть одну добу")
    peak = one(
        "WITH samples AS (SELECT m.observed_at_utc AS stamp,"
        "SUBSTRING_INDEX(SUBSTRING_INDEX(s.signal_key,'_',2),'_',-1) AS module,"
        "SUBSTRING(s.signal_key,LOCATE('_',s.signal_key,5)+1) AS field_key,"
        + scale + " AS mv" + criteria + "AND m.observed_at_utc BETWEEN %s AND %s),"
        "frames AS (SELECT stamp,module,"
        "MIN(CASE WHEN field_key='min_cell_voltage' THEN mv END) AS lo,"
        "MAX(CASE WHEN field_key='max_cell_voltage' THEN mv END) AS hi,"
        "COUNT(DISTINCT CASE WHEN LEFT(field_key,5)='cell_' THEN field_key END) AS n,"
        "MIN(CASE WHEN LEFT(field_key,5)='cell_' THEN mv END) AS cell_lo,"
        "MAX(CASE WHEN LEFT(field_key,5)='cell_' THEN mv END) AS cell_hi "
        "FROM samples GROUP BY stamp,module),"
        "spreads AS (SELECT stamp,module,CASE WHEN hi>=lo THEN hi-lo "
        "WHEN n>=2 THEN cell_hi-cell_lo END AS spread FROM frames) "
        "SELECT stamp,module,spread FROM spreads WHERE spread IS NOT NULL "
        "ORDER BY spread DESC,stamp DESC,CAST(module AS UNSIGNED) LIMIT 1",
        (device_id, CELL_FRAME_PATTERN, start, end))
    return jsonify(serialize({**scope,"peak": peak}))


def bms_latest_records(device_id,pattern,limit):
    # The correlated latest timestamp lookup can walk the time-only index
    # when a catalog signal has no samples. Bind both leading PK columns.
    catalog=timed_stage("bms_catalog",rows,
        "SELECT s.id,s.signal_key,s.unit FROM rakurs_signals s "
        "WHERE s.signal_key LIKE %s ESCAPE '!' AND REGEXP_LIKE(s.signal_key,%s,'c') "
        "ORDER BY s.signal_key LIMIT %s",("bms!_%",pattern,limit+1))
    if (len(catalog)>limit or len({s["id"] for s in catalog})!=len(catalog)
            or len({s["signal_key"] for s in catalog})!=len(catalog)):
        abort(409,description="Неоднозначний каталог BMS")
    branch=("SELECT * FROM (SELECT mx.device_id,mx.signal_id,mx.value_decimal,mx.quality,"
            "mx.observed_at_utc FROM rakurs_samples mx FORCE INDEX (PRIMARY) "
            "WHERE mx.device_id=%s AND mx.signal_id=%s "
            "ORDER BY mx.observed_at_utc DESC LIMIT 1) AS latest_bms")
    samples=[]
    for pos in range(0,len(catalog),32):
        group={s["id"]:s for s in catalog[pos:pos+32]}
        args=tuple(v for sid in group for v in (device_id,sid))
        batch=timed_stage("bms_latest",rows," UNION ALL ".join([branch]*len(group)),args)
        seen=set()
        for record in batch:
            sid=record["signal_id"]
            if sid not in group or sid in seen or record["device_id"]!=device_id:
                abort(409,description="Неоднозначні записи BMS")
            seen.add(sid)
            samples.append(dict(signal_key=group[sid]["signal_key"],unit=group[sid]["unit"],
                                value_decimal=record["value_decimal"],quality=record["quality"],
                                observed_at_utc=record["observed_at_utc"]))
    return samples,[r['signal_key'] for r in catalog]


@app.get("/api/v1/bms/cells")
def bms_cells():
    """Stored cell-level readings only, independent of the generic signal list limit."""
    scope=request.args.getlist("scope")
    if scope and scope!=["modules-v1"]:
        abort(400,description="Невідомий режим архіву BMS")
    master=bms_archive_master() if scope else None
    device_id=master["id"] if master else selected_overview_device_id()
    if device_id is None:
        return jsonify({"values":{}})
    pattern=MODULE_KEY if master else r"^bms_([1-9]|1[0-9]|20)_"+CELL_KEY+"$"
    limit=20*(64+len(MODULE_FIELDS)) if master else 1280
    samples,catalog_keys=bms_latest_records(device_id,pattern,limit)
    catalog_count=len(catalog_keys)
    if master:
        # Validate the latest row only. Never substitute an older good reading.
        from collections import Counter
        values,excluded={},Counter()
        inventory={key:{'state':'missing'} for key in catalog_keys}
        for row in samples:
            issue=module_sample_issue(row)
            if issue:
                excluded[issue]+=1
                inventory[row['signal_key']]={'state':'excluded','reason':issue}
            else:
                values[row["signal_key"]]=serialize(row)
                inventory[row['signal_key']]={'state':'observed'}
        return jsonify(scope="modules-v1",source_slot=1,device_key=master["device_key"],
                       primary_device_id=device_id,module_identity_verified=False,
                       catalog_count=catalog_count,without_sample=catalog_count-len(samples),
                       observed=len(samples),excluded=dict(excluded),values=values,inventory=inventory,
                       groups=sorted({int(k.split("_")[1]) for k in values}))
    return jsonify({"values":{r["signal_key"]:serialize(r) for r in samples},
                    "primary_device_id":device_id})


@app.get("/api/v1/bms/report-history")
def bms_report_history():
    """Exact stored MASTER reports; no inferred transitions, alarm meanings or SOH."""
    master=bms_archive_master()
    start,end=checked_utc("start"),checked_utc("end")
    if not 0 < (end-start).total_seconds() <= 25*3600:
        abort(400,description="Оберіть інтервал до 25 годин")
    field=request.args.get("field","")
    if field not in ("p3_0122","p3_0123","p3_0161"):
        abort(400,description="Непідтримуваний звіт")
    address={"p3_0122":220,"p3_0123":221,"p3_0161":592}[field]
    # Fetch a bounded, newest-first sample inventory. Rejected samples are
    # retained as gaps, rather than carrying an earlier valid word forward.
    limit=12000
    data=rows(
        "SELECT /*+ MAX_EXECUTION_TIME(2500) */ m.observed_at_utc,m.value_decimal,m.value_text,"
        "e.frame_id,e.poll_id,e.mapping_revision,"
        "CASE WHEN m.quality='good' AND m.ingest_source='rakurs_verified_decoder' "
        "AND (e.mapping_revision=b.mapping_revision OR COALESCE(JSON_CONTAINS(b.identity_variants_json,JSON_OBJECT('base_revision',b.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1) AND e.signal_id <=> b.signal_id "
        "AND p.slave_id=%s AND p.transport IN ('gateway','modbus-tcp') "
        "AND p.status='complete' AND p.quality='good' AND p.request_count=p.response_count "
        "AND p.response_count>0 AND p.exception_count=0 "
        "AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') AND fp.poll_id IS NOT NULL "
        "AND f.status='ok' AND f.function_code=3 AND f.captured_at_utc=m.observed_at_utc "
        "AND f.start_address<=%s AND f.start_address+f.requested_count>%s "
        "THEN 1 ELSE 0 END AS verified "
        "FROM rakurs_modbus_fields k STRAIGHT_JOIN rakurs_decoder_bindings b "
        "ON b.field_id=k.id AND b.device_id=%s AND b.enabled=1 AND b.function_code=3 "
        "AND b.start_address=%s AND b.word_count=1 AND b.serial_number=%s "
        "STRAIGHT_JOIN rakurs_modbus_field_samples m FORCE INDEX (PRIMARY) "
        "ON m.device_id=b.device_id AND m.field_id=b.field_id "
        "LEFT JOIN rakurs_decoded_evidence e ON e.device_id=m.device_id AND e.field_id=m.field_id "
        "AND e.observed_at_utc=m.observed_at_utc "
        "LEFT JOIN rakurs_modbus_frames f ON f.id=e.frame_id AND f.poll_id=e.poll_id AND f.device_id=e.device_id "
        "LEFT JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
        "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
        "WHERE k.field_key=%s AND (%s<>592 OR k.unit='Ah') AND m.observed_at_utc>=%s AND m.observed_at_utc<%s "
        "AND m.observed_at_utc<=UTC_TIMESTAMP(6) ORDER BY m.observed_at_utc DESC LIMIT %s",
        (master["modbus_address"],address,address,master["id"],address,master["serial_number"],field,address,start,end,limit+1))
    truncated=len(data)>limit
    points=[]
    rejected=0
    for r in reversed(data[:limit]):
        value=None
        if r["verified"]:
            try:
                if field=="p3_0161":
                    v=Decimal(str(r["value_decimal"]))
                    if v.is_finite() and 0<=v<=65535 and v==v.to_integral_value():value=int(v)
                else:
                    raw=str(r["value_text"] or "")
                    if re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]{4}",raw):
                        value=int(raw,16)
            except (ValueError,ArithmeticError,TypeError):
                pass
        if value is None:rejected+=1
        points.append({"observed_at_utc":r["observed_at_utc"],"value_decimal":value,
                       "quality":"good" if value is not None else "missing",
                       "frame_id":r["frame_id"] if value is not None else None,
                       "poll_id":r["poll_id"] if value is not None else None,
                       "mapping_revision":r["mapping_revision"] if value is not None else None})
    # Render bounded actual observations: first/last, code changes and rejected
    # boundaries. Full samples are exported; a code is not an alarm diagnosis.
    return jsonify(serialize(dict(method="bms_report_history_v1",source_slot=1,device_key=master["device_key"],
        field=field,address=address,unit="А·год" if field=="p3_0161" else "",
        start=start,end=end,points=points,observed=len(points),rejected=rejected,truncated=truncated,
        physical_meaning_verified=False,control_commands=False)))


# Project physical identity and status reports into the existing equipment list.
# Do not write derived samples, and do not interpret unknown codes as alarms.
METADATA_REPORTS={
    "p3_0001":("inverter_type","text"),"p3_0002":("inverter_address","address"),
    "p3_0003":("inverter_protocol","hex"),"p3_0004":("inverter_serial","text"),
    "p3_0008":("inverter_control_fw","hex"),"p3_0009":("inverter_comm_fw","hex"),
    "p3_0146":("inverter_status","code"),"p3_0148":("inverter_relay","bitmask"),
    "p3_0151":("inverter_alarm","bitmask"),"p3_0152":("inverter_fault","bitmask"),
    "p3_0119":("bms_current","bms_current_report"),
    "p3_0122":("battery_alarm","hex"),"p3_0123":("battery_fault","hex"),
    "p3_0125":("battery_bms_type","hex"),"p3_0149":("grid_status","bit"),
    "p3_0150":("generator_status","bit"),"p3_0180":("grid_power_factor","percent"),
}


def physical_metadata_reports(device_id,keys):
    shared_metadata={"bms_current","battery_alarm","battery_fault","battery_bms_type"}
    fields={f:(key,kind) for f,(key,kind) in METADATA_REPORTS.items() if key in keys and (key not in shared_metadata or device_id==1)}
    if device_id is None or not fields:
        return {}
    # Resolve field IDs before touching the growing sample table. Each UNION
    # branch binds both leading primary-key columns and selects one latest good
    # decoder sample; all evidence predicates run AFTER that selection.
    catalog=rows("SELECT id,field_key FROM rakurs_modbus_fields WHERE field_key IN ("+
                 ",".join(["%s"]*len(fields))+")",tuple(fields))
    ids=tuple(dict.fromkeys(r["id"] for r in catalog))
    if not ids:
        return {}
    if len(ids)!=len(catalog) or len({r["field_key"] for r in catalog})!=len(catalog):
        raise ValueError("Ambiguous metadata catalog")
    current_status_ids={r["id"] for r in catalog if r["field_key"] in ("p3_0149","p3_0180")}
    branch=("SELECT * FROM (SELECT x.device_id,x.field_id,x.value_decimal,x.value_text,"
            "x.quality,x.observed_at_utc,x.ingest_source FROM rakurs_modbus_field_samples x "
            "FORCE INDEX (PRIMARY) WHERE x.device_id=%s AND x.field_id=%s "
            "{accepted_filter}"
            "ORDER BY x.observed_at_utc DESC LIMIT 1) AS latest_metadata")
    # Grid bit and PF are current local reports, not last-accepted metadata.
    # Choose the newest row even if bad or imported, then test evidence.
    source="FROM ("+" UNION ALL ".join(branch.format(accepted_filter="" if fid in current_status_ids else
        "AND x.quality='good' AND x.ingest_source='rakurs_verified_decoder' ") for fid in ids)+") AS m "
    params=tuple(v for fid in ids for v in (device_id,fid))+tuple(fields)
    data=rows(
        "SELECT /*+ MAX_EXECUTION_TIME(2500) */ f.field_key,m.value_decimal,m.value_text,m.quality,m.observed_at_utc,m.ingest_source,p.modbus_address AS transport_unit_id,"
        "f.unit AS field_unit,b.signal_id AS binding_signal_id,e.signal_id AS evidence_signal_id, "
        "b.function_code AS binding_fc,b.start_address AS binding_start,b.word_count AS binding_count, "
        "JSON_EXTRACT(b.rule_json,'$.word_offsets') AS binding_offsets, "
        "TIMESTAMPDIFF(MICROSECOND,m.observed_at_utc,UTC_TIMESTAMP(6)) AS age_us "
        +source+
        "STRAIGHT_JOIN rakurs_modbus_fields f ON f.id=m.field_id "
        "STRAIGHT_JOIN rakurs_decoder_bindings b ON b.field_id=m.field_id AND b.device_id=m.device_id "
        "STRAIGHT_JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
        "STRAIGHT_JOIN rakurs_parallel_members p ON p.device_id=d.id "
        "STRAIGHT_JOIN rakurs_decoded_evidence e FORCE INDEX (PRIMARY) ON e.device_id=m.device_id AND e.field_id=m.field_id "
        "AND e.observed_at_utc=m.observed_at_utc AND (e.mapping_revision=b.mapping_revision OR COALESCE(JSON_CONTAINS(b.identity_variants_json,JSON_OBJECT('base_revision',b.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1) "
        "AND e.signal_id <=> b.signal_id "
        "STRAIGHT_JOIN rakurs_modbus_frames rf FORCE INDEX (PRIMARY) ON rf.id=e.frame_id AND rf.poll_id=e.poll_id "
        "AND rf.device_id=e.device_id AND rf.captured_at_utc=e.observed_at_utc "
        "AND rf.status='ok' AND rf.function_code=b.function_code AND rf.function_code IN (3,4) "
        "AND rf.start_address<=b.start_address "
        "AND b.start_address+COALESCE(CAST(JSON_UNQUOTE(JSON_EXTRACT(b.rule_json,'$.word_offsets[last]')) AS UNSIGNED)+1,b.word_count) "
        "<=rf.start_address+rf.requested_count "
        "STRAIGHT_JOIN rakurs_modbus_poll_runs rp FORCE INDEX (PRIMARY) ON rp.id=rf.poll_id AND rp.device_id=rf.device_id "
        "AND rp.slave_id=p.modbus_address AND rp.transport IN ('gateway','modbus-tcp') "
        "AND rp.status='complete' AND rp.quality='good' AND rp.request_count=rp.response_count "
        "AND rp.response_count>0 AND rp.exception_count=0 "
        "AND rp.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
        "STRAIGHT_JOIN rakurs_modbus_poll_fingerprints fp FORCE INDEX (PRIMARY) ON fp.poll_id=rp.id "
        "AND rf.captured_at_utc<=UTC_TIMESTAMP(6) "
        "WHERE b.enabled=1 AND d.kind='inverter' AND p.member_kind='physical' AND p.member_verified=1 "
        "AND p.transport_verified=1 AND m.quality='good' AND m.ingest_source='rakurs_verified_decoder' "
        "AND f.field_key IN ("+",".join(["%s"]*len(fields))+")",params)
    result={}
    for item in data:
        key,kind=fields[item["field_key"]]
        value=item["value_decimal"]
        raw=item["value_text"]
        unit=""
        if kind=="bms_current_report":
            # Last accepted engineering report, not a live system current.
            # The decoder deliberately leaves zero and 0xffff ambiguous.
            if item["field_unit"]!="A" or item["binding_signal_id"] is not None or item["evidence_signal_id"] is not None:
                continue
            if value is None:
                continue
            value=Decimal(str(value))
            if not value.is_finite() or not -1000<=value<=1000 or value in (0,-1) or value!=value.to_integral_value():
                continue
            result[key]=dict(signal_key=key,value_decimal=value,raw_value=None,unit="А",
                             quality=item["quality"],observed_at_utc=item["observed_at_utc"],
                             ingest_source=item["ingest_source"],metadata_report=True,
                             report_only=True,sign_verified=False,last_accepted_report=True,
                             aggregation_verified=False,source_field="p3_0119")
            continue
        if key=="grid_status":
            from .archive_integrity import selected_words
            if (item.get("field_unit") is not None or item.get("binding_fc")!=3 or
                    selected_words(dict(item,binding_active=1))!=[552] or raw is not None or
                    type(item.get("age_us")) is not int or not 0<=item["age_us"]<=120000000 or
                    value is None):
                continue
            try:
                bit=Decimal(str(value))
                if not bit.is_finite() or bit not in (0,1):continue
            except (ValueError,TypeError,ArithmeticError):
                continue
            result[key]=dict(signal_key=key,value_decimal=None,raw_value="Біт: "+str(int(bit)),unit="",
                quality=item["quality"],observed_at_utc=item["observed_at_utc"],
                ingest_source=item["ingest_source"],metadata_report=True,report_only=True,
                source_field="p3_0149",physical_state_verified=False,aggregation_verified=False)
            continue
        if key=="grid_power_factor":
            from .archive_integrity import selected_words
            if (item.get("field_unit")!="%" or item.get("binding_fc")!=3 or
                    selected_words(dict(item,binding_active=1))!=[621] or raw is not None or
                    type(item.get("age_us")) is not int or not 0<=item["age_us"]<=120000000 or
                    value is None):
                continue
            try:
                pf=Decimal(str(value))
                if not pf.is_finite() or not -100<=pf<=100:
                    continue
            except (ValueError,TypeError,ArithmeticError):
                continue
            result[key]=dict(signal_key=key,value_decimal=pf,raw_value=None,unit="%",
                quality=item["quality"],observed_at_utc=item["observed_at_utc"],
                ingest_source=item["ingest_source"],metadata_report=True,report_only=True,
                source_field="p3_0180",physical_pf_verified=False,aggregation_verified=False)
            continue
        if kind=="address":
            if value is None or not Decimal(str(value)).is_finite():continue
            raw=f"Unit ID {item['transport_unit_id']} · регістр 1: {int(value)}"
            value=None
        elif kind in ("number","percent"):
            if value is None or not Decimal(str(value)).is_finite():continue
            unit="%" if kind=="percent" else ""
            raw=None
        else:
            if kind=="bitmask":
                try:raw=json.loads(raw)["raw"]
                except (TypeError,ValueError,KeyError):continue
            elif kind=="hex":
                if not isinstance(raw,str) or not re.fullmatch(r"[0-9A-F]{4,32}",raw):continue
                raw="0x"+raw
            elif kind in ("code","bit"):
                if value is None:continue
                raw=("Код: " if kind=="code" else "Біт: ")+str(int(value))
            if not isinstance(raw,str) or not raw or len(raw)>128:continue
            value=None
        result[key]=dict(signal_key=key,value_decimal=value,raw_value=raw,unit=unit,
                         quality=item["quality"],observed_at_utc=item["observed_at_utc"],
                         ingest_source=item["ingest_source"],metadata_report=True)
    return result


@app.get("/api/v1/latest")
def latest():
    value = request.args.get("keys", "")
    keys = list(dict.fromkeys(k.strip() for k in value.split(",") if k.strip()))
    if not keys or len(keys) > MAX_KEYS or any(not KEY_RE.fullmatch(k) for k in keys):
        return jsonify({"error": "Некоректний перелік сигналів"}), 400
    device_id = selected_overview_device_id()
    # Shared BMS metadata is obtained only by the proven metadata path;
    # skip unrelated legacy signal history lookup entirely for these keys.
    shared_metadata={"bms_current","battery_alarm","battery_fault","battery_bms_type"}
    # Grid status and PF may only come from current exact local field reports.
    signal_keys=tuple(k for k in keys if k not in shared_metadata and k not in ("grid_power_factor","grid_status"))
    found = {item["signal_key"]:serialize(item)
             for item in timed_stage("latest_signals",current_selected_signal_rows,device_id,signal_keys)} if signal_keys else {}
    for key,item in timed_stage("latest_metadata",physical_metadata_reports,device_id,keys).items():
        if key not in found or found[key].get("ingest_source")!="rakurs_verified_decoder":
            found[key]=serialize(item)
    # An unverified or absent SOH is not a numeric health estimate.
    if "battery_soh" in found:
        soh=found["battery_soh"]
        try:
            value=Decimal(str(soh.get("value_decimal")))
            valid=(soh.get("register_verified") is True and soh.get("quality")=="good" and
                   soh.get("ingest_source")=="rakurs_verified_decoder" and soh.get("unit")=="%" and
                   value.is_finite() and 0<value<=100)
        except (ArithmeticError,ValueError,TypeError):
            valid=False
        if not valid:
            del found["battery_soh"]
        else:
            soh.update(report_only=True,system_soh_verified=False,capacity_weighted_soh_verified=False)
    for key,item in found.items():
        if key in ("grid_power","load_power","battery_power","battery_current") and item.get("ingest_source")=="rakurs_verified_decoder":
            item["report_only"]=True
            item["sign_verified"]=False
    return jsonify({"data_source": "mysql", "values": found,
                    "primary_device_id": device_id,
                    "aggregate_verified": False})


def checked_key():
    key = request.args.get("key", "")
    if not KEY_RE.fullmatch(key):
        abort(400, description="Некоректний сигнал")
    return key


def checked_utc(name):
    value = request.args.get(name, "")
    if len(value) > 40:
        abort(400, description="Некоректний часовий інтервал")
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date.tzinfo is None or date.utcoffset() is None:
            raise ValueError("timezone required")
        return date.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, OverflowError):
        abort(400, description="Неправильна дата " + name)


def device_archive_end(device_id):
    item = one("SELECT MAX(observed_at_utc) AS stamp FROM ("
               "SELECT (SELECT m.observed_at_utc FROM rakurs_samples m FORCE INDEX (PRIMARY) "
               "WHERE m.device_id=%s AND m.signal_id=s.id "
               "ORDER BY m.observed_at_utc DESC LIMIT 1) AS observed_at_utc "
               "FROM rakurs_signals s) AS latest_by_signal", (device_id,))
    return item.get("stamp") if item else None


def chart_points(device_id, key, start, end):
    """Keep actual first/last/min/max samples per time bucket; never invent averages.
    At most 960 points across the entire requested interval.
    Full raw history remains available separately for audit and CSV export.
    """
    empty = {"points": [], "truncated": False, "sample_count": 0, "resolution": "raw",
             "bucket_seconds": None, "start": serialize(start), "end": serialize(end)}
    if device_id is None or not start or not end or end < start:
        return empty
    where = (" FROM rakurs_samples AS m JOIN rakurs_signals AS s ON s.id=m.signal_id "
             "WHERE m.device_id=%s AND s.signal_key=%s "
             "AND m.observed_at_utc >= %s AND m.observed_at_utc <= %s")
    params = (device_id,key,start,end)
    count = one("SELECT COUNT(*) AS n" + where,params)
    n = int(count["n"]) if count else 0
    if n <= MAX_HISTORY:
        data = rows("SELECT m.observed_at_utc,m.value_decimal,m.raw_value,m.quality,s.unit" +
                    where + " ORDER BY m.observed_at_utc ASC LIMIT %s",params+(MAX_HISTORY,))
        return {**empty,"points":serialize(data),"sample_count":n}
    bucket_us = max(1, (int((end-start).total_seconds()*1000000)+240)//240)
    sql = (
        "WITH samples AS (SELECT m.observed_at_utc,m.value_decimal,m.raw_value,m.quality,s.unit,"
        "FLOOR(TIMESTAMPDIFF(MICROSECOND,%s,m.observed_at_utc)/%s) AS bucket_id" + where +
        "), ranked AS (SELECT samples.*,"
        "ROW_NUMBER() OVER (PARTITION BY bucket_id ORDER BY observed_at_utc) AS first_rank,"
        "ROW_NUMBER() OVER (PARTITION BY bucket_id ORDER BY observed_at_utc DESC) AS last_rank,"
        "ROW_NUMBER() OVER (PARTITION BY bucket_id ORDER BY value_decimal IS NULL,value_decimal,observed_at_utc) AS min_rank,"
        "ROW_NUMBER() OVER (PARTITION BY bucket_id ORDER BY value_decimal IS NULL,value_decimal DESC,observed_at_utc) AS max_rank "
        "FROM samples) SELECT observed_at_utc,value_decimal,raw_value,quality,unit,bucket_id "
        "FROM ranked WHERE first_rank=1 OR last_rank=1 OR min_rank=1 OR max_rank=1 ORDER BY observed_at_utc")
    data = rows(sql,(start,bucket_us)+params)
    return {**empty,"points":serialize(data),"sample_count":n,"resolution":"extrema",
            "bucket_seconds":bucket_us/1000000}


CHART_POINT_COLUMNS=("observed_at_utc","value_decimal","raw_value","quality","unit")


def compact_chart_points(report):
    """Lossless, opt-in chart wire encoding; no change to raw archive pages."""
    columns=CHART_POINT_COLUMNS+(("bucket_id",) if report["resolution"]=="extrema" else ())
    points=report["points"]
    if any(set(point)!=set(columns) for point in points):
        raise ValueError("Unexpected chart point fields")
    return {**report,"point_format":"compact-v1","columns":list(columns),
            "points":[[point[k] for k in columns] for point in points]}


# Lossless wire format for aligned common history. It changes only JSON
# representation, not cached records, arithmetic or decimal precision.
COMMON_BUCKET_FIELDS=("start","end","covered_seconds","expected_seconds","state")
COMMON_WIRE_CHANNELS=("load","battery","grid","pv")
COMMON_WIRE_ENERGY=("positive_kwh","negative_kwh","mean_kw")
COMMON_WIRE_ALIGNED=("pv1","pv2","soc","soc-other")
COMMON_WIRE_BRANCHES=("load1","load2","battery1","battery2","grid1","grid2")


def compact_common_history(report):
    """Pack known aligned buckets; preserve full payload on unknown schemas."""
    buckets=report.get("buckets")
    if not isinstance(buckets,list) or not buckets:
        return report
    gen=report.get("generator_history")=="verified_master_full_interval_v1"
    fields=set(COMMON_BUCKET_FIELDS)|{"channels","aligned_values","branch_values"}
    if gen:
        fields.add("generator_mean_kw")
    packed=[]
    for b in buckets:
        if (not isinstance(b,dict) or set(b)!=fields
                or not isinstance(b["channels"],dict)
                or set(b["channels"])!=set(COMMON_WIRE_CHANNELS)
                or any(not isinstance(c,dict) or set(c)!=set(COMMON_WIRE_ENERGY)
                       for c in b["channels"].values())
                or not isinstance(b["aligned_values"],dict)
                or set(b["aligned_values"])!=set(COMMON_WIRE_ALIGNED)
                or not isinstance(b["branch_values"],dict)
                or set(b["branch_values"])!=set(COMMON_WIRE_BRANCHES)):
            return report
        row=[b[k] for k in COMMON_BUCKET_FIELDS]
        row.extend(b["channels"][ch][k] for ch in COMMON_WIRE_CHANNELS for k in COMMON_WIRE_ENERGY)
        row.extend(b["aligned_values"][k] for k in COMMON_WIRE_ALIGNED)
        row.extend(b["branch_values"][k] for k in COMMON_WIRE_BRANCHES)
        if gen:
            row.append(b["generator_mean_kw"])
        packed.append(row)
    return {**report,"bucket_format":"common-compact-v1","buckets":packed}


def chart_payload(device_id,key,start,end):
    wire_format=request.args.get("format","full")
    if wire_format not in ("full","compact-v1"):
        abort(400,description="Некоректний формат графіка")
    report=timed_stage("chart",chart_points,device_id,key,start,end)
    return timed_stage("chartpack",compact_chart_points,report) if wire_format=="compact-v1" else report


# Explicit field-backed history aliases. Do not merge these with legacy
# registered signals or silently mix different decoder mapping revisions.
FIELD_HISTORY_KEYS={
    "bms_current":"p3_0119",
    "bms_temperature":"v1053_0217",
    "generator_total_hours":"v1053_0512",
    "generator_day_hours":"v1053_0539",
}


def field_history_device():
    key=request.args.get("device","")
    if key:
        return parallel_selected_device()
    return next((d for d in parallel_registered_devices() if d.get("slot_no")==1),None)


def field_history_payload(device,key,start,end,*,auto=False,before=None,around=None,page_size=MAX_HISTORY,count_only=False,engineering=False,read_rows=None,read_one=None):
    read_rows=rows if read_rows is None else read_rows
    read_one=one if read_one is None else read_one
    field=FIELD_HISTORY_KEYS[key]
    _,label,source_unit,unit=LIVE_FIELD_REPORTS[field]
    meta={"points":[],"truncated":False,"sample_count":0,"resolution":"raw",
          "bucket_seconds":None,"start":serialize(start),"end":serialize(end),
          "signal_key":key,"signal":{"signal_key":key,"label_uk":label,"unit":unit},
          "field_key":field,"history_source":"verified_modbus_fields",
          "mapping_scope":"current_revision","aggregation_verified":False,
          "report_only":True,"sign_verified":False,
          "primary_device_id":device.get("id") if device else None,
          "device_key":device.get("device_key") if device else None}
    wire_format=request.args.get("format","full") if auto else "full"
    if auto and wire_format not in ("full","compact-v1"):
        abort(400,description="Некоректний формат графіка")
    def finish(report):
        return compact_chart_points(report) if auto and around is None and wire_format=="compact-v1" else report
    slot=device.get("slot_no") if device else None
    if (not device or slot not in (1,2) or device.get("kind")!="inverter"
        or device.get("member_verified")!=1 or device.get("transport_verified")!=1
        or device.get("device_key")!=f"deye_inverter_{slot}"):
        return finish(dict(meta,state="unavailable",reason="unverified_device"))
    if key.startswith("bms_") and slot!=1:
        return finish(dict(meta,state="not_applicable",reason="bms_can_slot_1_only"))
    if key.startswith("bms_"):
        meta.update(source_slot=1,source_scope="shared_bms")
    if start is None or end is None or end<start:
        return finish(meta)
    evidence=(
           " FROM rakurs_decoded_evidence e "
           "STRAIGHT_JOIN rakurs_modbus_frames f ON f.id=e.frame_id AND f.poll_id=e.poll_id "
           "AND f.device_id=e.device_id AND f.captured_at_utc=e.observed_at_utc "
           "AND f.status='ok' AND f.function_code IN (3,4) "
           "STRAIGHT_JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
           "AND p.quality='good' AND p.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
           "STRAIGHT_JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
           "WHERE e.device_id=m.device_id AND e.field_id=m.field_id "
           "AND e.observed_at_utc=m.observed_at_utc AND (e.mapping_revision=b.mapping_revision OR COALESCE(JSON_CONTAINS(b.identity_variants_json,JSON_OBJECT('base_revision',b.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1) "
           "AND e.signal_id <=> b.signal_id")
    where=(" FROM rakurs_modbus_fields k "
           "STRAIGHT_JOIN rakurs_decoder_bindings b ON b.field_id=k.id AND b.device_id=%s "
           "AND b.enabled=1 AND b.signal_id IS NULL "
           "STRAIGHT_JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
           "STRAIGHT_JOIN rakurs_modbus_field_samples m FORCE INDEX (PRIMARY) "
           "ON m.device_id=b.device_id AND m.field_id=b.field_id "
           "WHERE k.field_key=%s AND k.unit=%s "
           "AND m.observed_at_utc BETWEEN %s AND %s "
           "AND m.quality='good' AND m.ingest_source='rakurs_verified_decoder' "
           "AND m.value_decimal IS NOT NULL AND EXISTS (SELECT 1"+evidence+")")
    params=(device["id"],field,source_unit,start,end)
    if key=="bms_current":
        where+=" AND m.value_decimal NOT IN (0,-1) AND ABS(m.value_decimal)<=1000 AND m.value_decimal=TRUNCATE(m.value_decimal,0)"
    if count_only:
        count=read_one("SELECT /*+ MAX_EXECUTION_TIME(1500) */ COUNT(*) AS n"+where,params)
        return dict(meta,sample_count=int(count["n"]) if count else 0)
    select=("SELECT m.observed_at_utc,m.value_decimal,CAST(m.raw_registers_json AS CHAR) AS raw_value,"
            "m.quality,%s AS unit")
    if engineering:
        select+=(",m.ingest_source,(SELECT e.mapping_revision"+evidence+
                 " ORDER BY e.frame_id,e.poll_id LIMIT 1) AS mapping_revision,"
                 "(SELECT JSON_OBJECT('field_id',e.field_id,'frame_id',e.frame_id,'poll_id',e.poll_id,"
                 "'mapping_revision',e.mapping_revision)"+evidence+
                 " ORDER BY e.frame_id,e.poll_id LIMIT 1) AS archive_reference")

    if around is not None:
        prior=read_rows(select+where+" AND m.observed_at_utc<=%s ORDER BY m.observed_at_utc DESC LIMIT 4",
                   (unit,)+params+(around,))
        later=read_rows(select+where+" AND m.observed_at_utc>%s ORDER BY m.observed_at_utc ASC LIMIT 3",
                   (unit,)+params+(around,))
        points=list(reversed(prior))+later
        return dict(meta,points=serialize(points),sample_count=len(points))
    if not auto:
        extra=" AND m.observed_at_utc<%s" if before is not None else ""
        data=read_rows(select+where+extra+" ORDER BY m.observed_at_utc DESC LIMIT %s",
                  (unit,)+params+((before,) if before is not None else ())+(page_size+1,))
        truncated=len(data)>page_size
        points=list(reversed(data[:page_size]))
        return dict(meta,points=serialize(points),sample_count=len(points),truncated=truncated,
                    next_before=serialize(points[0]["observed_at_utc"]) if truncated and points else None)
    count=read_one("SELECT COUNT(*) AS n"+where,params)
    n=int(count["n"]) if count else 0
    if n<=MAX_HISTORY:
        points=read_rows(select+where+" ORDER BY m.observed_at_utc ASC LIMIT %s",
                    (unit,)+params+(MAX_HISTORY,))
        return finish(dict(meta,points=serialize(points),sample_count=n))
    # Keep real first/last/min/max per bucket, no averaging or invented times.
    span=end-start
    span_us=(span.days*86400+span.seconds)*1000000+span.microseconds
    bucket_us=max(1,(span_us+240)//240)
    sql=("WITH samples AS ("+select+",FLOOR(TIMESTAMPDIFF(MICROSECOND,%s,m.observed_at_utc)/%s) AS bucket_id"+where+
         "), ranked AS (SELECT samples.*,"
         "ROW_NUMBER() OVER (PARTITION BY bucket_id ORDER BY observed_at_utc) AS first_rank,"
         "ROW_NUMBER() OVER (PARTITION BY bucket_id ORDER BY observed_at_utc DESC) AS last_rank,"
         "ROW_NUMBER() OVER (PARTITION BY bucket_id ORDER BY value_decimal,observed_at_utc) AS min_rank,"
         "ROW_NUMBER() OVER (PARTITION BY bucket_id ORDER BY value_decimal DESC,observed_at_utc) AS max_rank "
         "FROM samples) SELECT observed_at_utc,value_decimal,raw_value,quality,unit,bucket_id "
         "FROM ranked WHERE first_rank=1 OR last_rank=1 OR min_rank=1 OR max_rank=1 ORDER BY observed_at_utc")
    points=read_rows(sql,(unit,start,bucket_us)+params)
    return finish(dict(meta,points=serialize(points),sample_count=n,resolution="extrema",
                       bucket_seconds=bucket_us/1000000))


@app.get("/api/v1/history")
def history():
    key = checked_key()
    try:
        hours = int(request.args.get("hours", "24"))
    except ValueError:
        return jsonify({"error": "Некоректний проміжок часу"}), 400
    if not 1 <= hours <= 168:
        return jsonify({"error": "Доступно 1–168 годин"}), 400
    anchor = request.args.get("anchor", "now")
    if anchor not in {"now", "latest"}:
        abort(400, description="Некоректна прив'язка періоду")
    if key in FIELD_HISTORY_KEYS:
        device=field_history_device()
        end=device_archive_end(device["id"]) if device and anchor=="latest" else datetime.now(timezone.utc).replace(tzinfo=None)
        return jsonify({"data_source":"mysql","hours":hours,
                        **field_history_payload(device,key,end-timedelta(hours=hours) if end else None,end,
                                                auto=request.args.get("resolution")=="auto")})
    device_id = selected_overview_device_id()
    if device_id is None:
        return jsonify({"data_source": "mysql", "signal": None,
                        "hours": hours, "points": [], "truncated": False})
    signal = one(
        "SELECT s.signal_key,s.label_uk,s.unit FROM rakurs_signals AS s "
        "JOIN rakurs_samples AS m ON m.signal_id=s.id "
        "WHERE m.device_id=%s AND s.signal_key=%s LIMIT 1",
        (device_id, key),
    )
    if signal is None:
        return jsonify({"data_source": "mysql", "signal": None,
                        "hours": hours, "points": [], "truncated": False,
                        "primary_device_id": device_id,
                        "aggregate_verified": False})
    if request.args.get("resolution") == "auto":
        end = device_archive_end(device_id) if anchor == "latest" else datetime.now(timezone.utc).replace(tzinfo=None)
        start = end-timedelta(hours=hours) if end else None
        return jsonify({"data_source":"mysql","signal":signal,"hours":hours,
                        "primary_device_id":device_id,"aggregate_verified":False,
                        **chart_payload(device_id,key,start,end)})
    # All signals of the selected device share one archive endpoint; do not
    # move the window independently for every graph.
    cutoff = "%s" if anchor == "latest" else "UTC_TIMESTAMP(6)"
    end = device_archive_end(device_id) if anchor == "latest" else None
    cutoff_args = (end,) if anchor == "latest" else ()
    data = rows(
        "SELECT m.observed_at_utc,m.received_at_utc,m.value_decimal,"
        "m.raw_value,m.quality,m.ingest_source FROM rakurs_samples AS m "
        "JOIN rakurs_signals AS s ON s.id=m.signal_id "
        "WHERE m.device_id=%s AND s.signal_key=%s "
        "AND m.observed_at_utc>=" + cutoff + "-INTERVAL %s HOUR "
        "ORDER BY m.observed_at_utc DESC LIMIT %s",
        (device_id, key) + cutoff_args + (hours, MAX_HISTORY + 1),
    )
    truncated = len(data) > MAX_HISTORY
    points = data[:MAX_HISTORY]
    points.reverse()
    return jsonify({
        "data_source": "mysql", "signal": signal, "hours": hours,
        "points": serialize(points), "truncated": truncated,
        "primary_device_id": device_id, "aggregate_verified": False,
    })


ENERGY_COUNTERS = ("pv_energy_total", "load_energy_total", "grid_import_total",
                   "grid_export_total", "battery_charge_total", "battery_discharge_total")


def profile_bounds(day, period):
    """Return actual Kyiv calendar buckets, including 23/25-hour DST days."""
    zone = ZoneInfo("Europe/Kyiv")
    opening = day.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=zone)
    if period in {"month", "year"}:
        opening = opening.replace(day=1)
        if period == "year":
            opening = opening.replace(month=1)
            following = opening.replace(year=opening.year+1)
        else:
            following = (opening + timedelta(days=32)).replace(day=1)
        dates = []
        while opening < following:
            nxt = ((opening + timedelta(days=32)).replace(day=1)
                   if period == "year" else opening + timedelta(days=1))
            dates.append((opening.astimezone(timezone.utc).replace(tzinfo=None),
                          nxt.astimezone(timezone.utc).replace(tzinfo=None),
                          opening.strftime("%m" if period == "year" else "%d"),
                          opening.date().isoformat()))
            opening = nxt
        return dates
    end = (opening + timedelta(days=1)).astimezone(timezone.utc).replace(tzinfo=None)
    cursor = opening.astimezone(timezone.utc).replace(tzinfo=None)
    dates = []
    while cursor < end:
        local = cursor.replace(tzinfo=timezone.utc).astimezone(zone)
        dates.append((cursor, cursor+timedelta(hours=1),
                      local.strftime("%H:%M"), local.strftime("%H:%M%z")))
        cursor += timedelta(hours=1)
    return dates


def profile_counter_rows(device_id, keys, buckets):
    if not keys or not buckets:
        return []
    # Calendar boundaries are generated server-side; scan only indexed counter
    # ranges. Window LAG detects resets, including interior decreases. Return
    # at most one row per bucket/signal, not the full monthly raw archive.
    bounds = " UNION ALL ".join(
        "SELECT %s AS bucket, CAST(%s AS DATETIME(6)) AS lo, CAST(%s AS DATETIME(6)) AS hi"
        for _ in buckets)
    params = tuple(x for i,(lo,hi,_,_) in enumerate(buckets) for x in (i,lo,hi))
    marks = ",".join(["%s"]*len(keys))
    return rows(
        "WITH bounds AS ("+bounds+"), ordered AS ("
        "SELECT b.bucket,s.signal_key,s.unit,m.observed_at_utc AS t,CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END AS v,"
        "LAG(CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END) OVER (PARTITION BY b.bucket,s.id ORDER BY m.observed_at_utc) AS prev,"
        "LAG(m.observed_at_utc) OVER (PARTITION BY b.bucket,s.id ORDER BY m.observed_at_utc) AS prev_at "
        "FROM bounds b CROSS JOIN rakurs_signals s "
        "STRAIGHT_JOIN rakurs_samples m ON m.device_id=%s AND m.signal_id=s.id "
        "AND m.observed_at_utc BETWEEN b.lo AND b.hi "
        "WHERE s.signal_key IN ("+marks+")) "
        "SELECT bucket,signal_key,unit,COUNT(*) AS n,COUNT(v) AS valid_n,MIN(t) AS first_at,"
        "MAX(t) AS last_at,MIN(v) AS opening,MAX(v) AS closing,"
        "SUM(CASE WHEN prev>v THEN 1 ELSE 0 END) AS decreases,"
        "MAX(TIMESTAMPDIFF(MICROSECOND,prev_at,t)) AS max_gap_us "
        "FROM ordered GROUP BY bucket,signal_key,unit",
        params+(device_id,)+tuple(keys))


def calendar_counter_batch_rows(requests, buckets):
    """Scan device/signal ranges once; assign exact calendar boundaries later."""
    if not buckets or not requests:
        return []
    if len(requests) > 2 or len({d for d, _ in requests}) != len(requests):
        raise ValueError("Expected distinct registered slots")
    if any(lo >= hi for lo, hi, *_ in buckets) or any(
        a[1] != b[0] for a, b in zip(buckets, buckets[1:])
    ):
        raise ValueError("Expected contiguous calendar windows")
    bounds = " UNION ALL ".join(
        "SELECT %s AS bucket,CAST(%s AS DATETIME(6)) AS lo,CAST(%s AS DATETIME(6)) AS hi"
        for _ in buckets
    )
    params = [x for i, (lo, hi, *_) in enumerate(buckets) for x in (i, lo, hi)]
    parts = []
    for device_id, keys in requests:
        keys = tuple(dict.fromkeys(keys))
        if not keys:
            continue
        marks = ",".join(["%s"] * len(keys))
        parts.append(
            "SELECT m.device_id,s.id AS sid,s.signal_key,s.unit,m.observed_at_utc AS t,"
            "CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END AS v FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m "
            "ON m.device_id=%s AND m.signal_id=s.id AND m.observed_at_utc BETWEEN %s AND %s "
            "WHERE s.signal_key IN (" + marks + ")"
        )
        params.extend((device_id, buckets[0][0], buckets[-1][1], *keys))
    if not parts:
        return []
    return rows(
        "WITH bounds AS (" + bounds + "), raw AS (" + " UNION ALL ".join(parts) + "), "
        "ordered AS (SELECT raw.*,LAG(v) OVER (PARTITION BY device_id,sid ORDER BY t) AS prev,"
        "LAG(t) OVER (PARTITION BY device_id,sid ORDER BY t) AS prev_at FROM raw) "
        "SELECT device_id,b.bucket,signal_key,unit,COUNT(*) AS n,COUNT(v) AS valid_n,"
        "MIN(t) AS first_at,MAX(t) AS last_at,MIN(v) AS opening,MAX(v) AS closing,"
        "SUM(CASE WHEN prev_at>=b.lo AND prev>v THEN 1 ELSE 0 END) AS decreases,"
        "MAX(CASE WHEN prev_at>=b.lo THEN TIMESTAMPDIFF(MICROSECOND,prev_at,t) END) AS max_gap_us "
        "FROM ordered STRAIGHT_JOIN bounds b ON t BETWEEN b.lo AND b.hi "
        "GROUP BY device_id,b.bucket,signal_key,unit", tuple(params)
    )


def profile_reading(row, lo, hi):
    out={"value":None,"status":"missing"}
    if not row:
        return out
    out.update(first_at=row["first_at"],last_at=row["last_at"],
               samples=int(row["n"]),
               max_gap_seconds=float(row["max_gap_us"])/1_000_000 if row.get("max_gap_us") is not None else None)
    if (row["unit"] not in {"кВт·год","кВт⋅год","кВт*год","kWh","кВт·г"}
            or row["valid_n"]!=row["n"] or row["opening"] is None
            or row["opening"]<0):
        out["status"]="invalid"
    elif row["decreases"]:
        out["status"]="reset"
    elif row["n"]>=2 and row["last_at"]>row["first_at"]:
        out.update(value=row["closing"]-row["opening"],
                   status="full" if row["first_at"]==lo and row["last_at"]==hi else "partial")
    return out


def energy_profile_request():
    period=request.args.get("period","day")
    if period not in {"day","month","year"}:
        abort(400,description="Період: доба, місяць або рік")
    try:
        raw=request.args.get("date","")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}",raw):
            raise ValueError("date")
        day=datetime.strptime(raw,"%Y-%m-%d")
        if not 2000<=day.year<=2100:
            raise ValueError("year")
    except ValueError:
        abort(400,description="Некоректна дата")
    return day,period


def build_energy_profile(day,period,compare_shared=False,devices=None,hourly=True,preloaded=None,legacy_calendar=False):
    buckets=profile_bounds(day,period)
    if devices is None:
        devices=parallel_registered_devices()
    read=hourly_counter_rows if hourly and period=="day" else profile_counter_rows
    channels={"pv1":None,"pv2":None,**{k:None for k in ENERGY_COUNTERS[1:]}}
    # Shared counters use exactly one registered report, never sum both.
    # Physical attribution remains unverified.
    for d in devices:
        channels["pv"+str(d["slot_no"])]=(d,"pv_energy_total")
    primary=next((d for d in devices if d["slot_no"]==1),None)
    if primary:
        for key in ENERGY_COUNTERS[1:]:
            channels[key]=(primary,key)
    found={}
    secondary=next((d for d in devices if d["slot_no"]==2),None)
    requests=[]
    for device in devices:
        keys=[s[1] for s in channels.values() if s and s[0]["id"]==device["id"]]
        if compare_shared and secondary and device["id"]==secondary["id"]:
            keys=list(dict.fromkeys(keys+list(ENERGY_COUNTERS[1:])))
        if keys:requests.append((device["id"],keys))
    if preloaded is not None:
        found=preloaded
    elif hourly and period=="day" and len(requests)>1:
        for r in hourly_counter_batch_rows(requests,buckets):
            found[(r["device_id"],r["signal_key"],int(r["bucket"]))]=r
    elif period=="month" and len(requests)==2 and not compare_shared and not legacy_calendar:
        # Only the measured two-slot monthly scenario is promoted in V76.
        for r in calendar_counter_batch_rows(requests,buckets):
            found[(r["device_id"],r["signal_key"],int(r["bucket"]))]=r
    else:
        for device_id,keys in requests:
            for r in read(device_id,keys,buckets):
                found[(device_id,r["signal_key"],int(r["bucket"]))]=r
    output=[]
    for i,(lo,hi,label,local_key) in enumerate(buckets):
        values={}
        for channel,source in channels.items():
            row=found.get((source[0]["id"],source[1],i)) if source else None
            values[channel]=profile_reading(row,lo,hi)
        bucket={"start":lo,"end":hi,"label":label,"local_key":local_key,"channels":values}
        if compare_shared:
            bucket["secondary_shared"]={key:profile_reading(found.get((secondary["id"],key,i)) if secondary else None,lo,hi) for key in ENERGY_COUNTERS[1:]}
        output.append(bucket)
    return {"period":period,"date":day.date().isoformat(),"buckets":output,
            "sources":{k:{"device":v[0]["device_key"],"key":v[1]} for k,v in channels.items() if v},
            "aggregation_verified":False}



def bounded_counter_profile(day,period,compare=False,calendar=False,branch_sum=False):
    from . import counter_estimates as ce
    devices=parallel_registered_devices()
    buckets=profile_bounds(day,period)
    if branch_sum and period in ("month","year") and not app.testing and request.args.get("fresh")!="1":
        from . import daily_report_cache as cache
        path=cache.configured_path()
        if path is not None:
            g.read_cache_state="materialized_hourly_counter_ledger"
            return cache.calendar_profile(path,day,period,devices,buckets,profile_bounds)
    requests=[(1,k) for k in ce.COUNTERS]+[(2,k) for k in (ce.COUNTERS if compare else ("pv_energy_total",))]
    if calendar:
        from .counter_calendar import hourly_windows,calendar_report
        hours=hourly_windows(buckets)
        # The branch-sum UI must use the same strict commissioned revision
        # families as the site counter ledger, while keeping its 12-channel scope.
        cutoff,result,errors=ce.load_estimates(open_db,None,devices,requests,hours,site_counters=True) if branch_sum else ce.load_estimates(open_db,None,devices,requests,hours)
        hourly=ce.profile(devices,hours,cutoff,result,errors,period,day.date().isoformat(),compare)
        return calendar_report(hourly,buckets,branch_sum=branch_sum)
    cutoff,result,errors=ce.load_estimates(open_db,None,devices,requests,buckets)
    return ce.profile(devices,buckets,cutoff,result,errors,period,day.date().isoformat(),compare)


@app.get("/api/v1/energy/profile")
def energy_profile():
    day,period=energy_profile_request()
    method=request.args.get("method")
    if method in ("bounded-v1","calendar-v1","branch-calendar-v1"):
        branch=method=="branch-calendar-v1"
        try:
            if branch and period=="day":
                cached=materialized_daily_report("energy",day)
                if cached is not None:return jsonify(cached)
            return jsonify(serialize(bounded_counter_profile(day,period,compare=branch,calendar=method!="bounded-v1",branch_sum=branch)))
        except (TimeoutError,pymysql.MySQLError,ValueError):
            LOGGER.warning("Bounded counter profile unavailable")
            return jsonify({"state":"unavailable","method":"bounded_linear_counter_boundary_v1",
                            "reason":"archive_read_or_budget_unavailable","buckets":[],"aggregation_verified":False})
    return jsonify(serialize(build_energy_profile(day,period)))


BALANCE_CHANNELS=("pv1","pv2",*ENERGY_COUNTERS[1:])

def counter_window(reading):
    if reading.get("status") not in {"full","partial"}:
        return None
    first,last=reading.get("first_at"),reading.get("last_at")
    value=reading.get("value")
    if not isinstance(first,datetime) or not isinstance(last,datetime) or first>=last or value is None:
        return None
    try:
        value=Decimal(str(value))
        if not value.is_finite() or value<0:return None
    except (ValueError,ArithmeticError):
        return None
    return first,last,value


def allocation_bounds_report(buckets, expected_seconds):
    """Feasible energy-allocation bounds, never measured source attribution.

    Under a lossless single-node accounting model each incoming channel can
    supply any outgoing channel. For source amount S, sink amount T and total
    flow F, the feasible allocation is max(0,S+T-F)..min(S,T).
    Evaluate separately by observed window before summing. Exclude missing,
    unaligned, conflicting shared reports and any nonzero balance residual.
    """
    keys=("pv_to_load", "pv_retained", "nongrid_to_load", "grid_to_load")
    sums={k:[Decimal(0),Decimal(0)] for k in keys}
    denominators={"pv_to_load":Decimal(0),"pv_retained":Decimal(0),
                  "nongrid_to_load":Decimal(0),"grid_to_load":Decimal(0)}
    counts={"missing_or_unaligned":0,"shared_not_aligned":0,"nonzero_residual":0}
    seconds=0
    accepted=0
    details=[]
    for row in buckets:
        entry={"local_key":row["local_key"],"state":None,"bounds":None}
        balance=row.get("balance")
        if row.get("state") not in {"full","partial"} or not balance:
            state="missing_or_unaligned"
        elif any(row.get("shared_comparison",{}).get(k,{}).get("state")!="aligned"
                 for k in ENERGY_COUNTERS[1:]):
            state="shared_not_aligned"
        elif balance["residual_kwh"]!=0:
            state="nonzero_residual"
        else:
            state="accepted"
            v={k:counter_window(row["channels"][k])[2] for k in BALANCE_CHANNELS}
            pv=v["pv1"]+v["pv2"]
            load=v["load_energy_total"]
            grid=v["grid_import_total"]
            non_grid=pv+v["battery_discharge_total"]
            retained_sink=load+v["battery_charge_total"]
            total=balance["incoming_kwh"]
            pairs={"pv_to_load":(pv,load,load),"pv_retained":(pv,retained_sink,pv),
                   "nongrid_to_load":(non_grid,load,load),"grid_to_load":(grid,load,load)}
            entry["bounds"]={}
            for k,(source,sink,denominator) in pairs.items():
                low=max(Decimal(0),source+sink-total)
                high=min(source,sink)
                sums[k][0]+=low
                sums[k][1]+=high
                denominators[k]+=denominator
                entry["bounds"][k]={"lower_kwh":low,"upper_kwh":high}
            seconds+=balance["seconds"]
            accepted+=1
        entry["state"]=state
        if state!="accepted":
            counts[state]+=1
        details.append(entry)
    metrics={}
    for k,(low,high) in sums.items():
        denom=denominators[k]
        metrics[k]={"lower_kwh":low if accepted else None,
                    "upper_kwh":high if accepted else None,
                    "denominator_kwh":denom if accepted else None,
                    "lower_pct":100*low/denom if denom>0 else None,
                    "upper_pct":100*high/denom if denom>0 else None}
    return {"state":"available" if accepted else "no_eligible_windows",
            "method":"lossless_single_node_transport_bounds_per_window",
            "physical_attribution_verified":False,
            "accepted_intervals":accepted,"accepted_seconds":seconds,
            "expected_seconds":expected_seconds,
            "coverage_pct":round(100*seconds/expected_seconds,4) if expected_seconds else 0,
            "excluded":counts,"metrics":metrics,"buckets":details}


def consumption_indicators(buckets,totals,matched_seconds):
    """Matched-window demand, not instantaneous peaks or source attribution."""
    if not matched_seconds:
        return {"mean_load_kw":None,"peak_interval_load":None,
                "net_grid_import_kwh":None,"pv_to_load_energy_ratio_pct":None}
    peaks=[]
    for row in buckets:
        balance=row.get("balance")
        if balance is None:continue
        load=counter_window(row["channels"]["load_energy_total"])[2]
        average=load*3600/Decimal(str(balance["seconds"]))
        peaks.append({"average_kw":average,"first_at":balance["first_at"],"last_at":balance["last_at"],
                      "local_key":row["local_key"]})
    load=totals["load_energy_total"]
    return {"mean_load_kw":load*3600/Decimal(str(matched_seconds)),
            "peak_interval_load":max(peaks,key=lambda r:r["average_kw"]) if peaks else None,
            "net_grid_import_kwh":totals["grid_import_total"]-totals["grid_export_total"],
            "pv_to_load_energy_ratio_pct":100*(totals["pv1"]+totals["pv2"])/load if load>0 else None}


def balance_report(profile):
    """Algebra of stored counter deltas, not a physical efficiency/loss claim."""
    totals={k:Decimal(0) for k in BALANCE_CHANNELS}
    output=[]
    expected_seconds=matched_seconds=0
    matched_buckets=full_buckets=0
    counts={"missing_or_invalid":0,"unaligned":0}
    shared_stats={k:{"aligned":0,"different":0,"unavailable":0,"unaligned":0} for k in ENERGY_COUNTERS[1:]}
    # Counter boundary coverage is not sampling continuity. Report only
    # observed within-window gaps; never invent a required sampling cadence.
    sampling={k:{"windows_with_gap":0,"max_gap_seconds":None} for k in BALANCE_CHANNELS}
    for b in profile["buckets"]:
        lo,hi=b["start"],b["end"]
        expected_seconds+=(hi-lo).total_seconds()
        channels=b["channels"]
        windows={k:counter_window(channels.get(k,{})) for k in BALANCE_CHANNELS}
        comparison={}
        for k in ENERGY_COUNTERS[1:]:
            a,c=windows[k],counter_window(b.get("secondary_shared",{}).get(k,{}))
            if a is None or c is None:
                result={"state":"unavailable","delta":None}
            elif a[:2]!=c[:2]:
                result={"state":"unaligned","delta":None}
            else:
                d=c[2]-a[2]
                result={"state":"different" if d else "aligned","delta":d,"first_at":a[0],"last_at":a[1]}
            shared_stats[k][result["state"]]+=1
            comparison[k]=result
        row={"start":lo,"end":hi,"label":b["label"],"local_key":b["local_key"],
             "channels":channels,"shared_comparison":comparison,"balance":None}
        if any(v is None for v in windows.values()):
            row["state"]="missing_or_invalid"
        elif len({v[:2] for v in windows.values()})!=1:
            row["state"]="unaligned"
        else:
            first,last=windows["pv1"][:2]
            if not lo<=first<last<=hi:
                row["state"]="unaligned"
            else:
                v={k:w[2] for k,w in windows.items()}
                incoming=v["pv1"]+v["pv2"]+v["grid_import_total"]+v["battery_discharge_total"]
                outgoing=v["load_energy_total"]+v["grid_export_total"]+v["battery_charge_total"]
                seconds=(last-first).total_seconds()
                full=first==lo and last==hi
                row.update(state="full" if full else "partial",balance={"first_at":first,"last_at":last,"seconds":seconds,
                           "incoming_kwh":incoming,"outgoing_kwh":outgoing,"residual_kwh":incoming-outgoing})
                matched_buckets+=1
                full_buckets+=int(full)
                matched_seconds+=seconds
                for k in totals:
                    totals[k]+=v[k]
                    gap=channels[k].get("max_gap_seconds")
                    if gap is not None:
                        q=sampling[k]
                        q["windows_with_gap"]+=1
                        q["max_gap_seconds"]=gap if q["max_gap_seconds"] is None else max(q["max_gap_seconds"],gap)
        if row["state"] in counts:counts[row["state"]]+=1
        output.append(row)
    summary={"expected_seconds":expected_seconds,"matched_seconds":matched_seconds,
             "expected_buckets":len(output),"matched_buckets":matched_buckets,"full_buckets":full_buckets,
             "excluded":counts,"coverage_pct":round(100*matched_seconds/expected_seconds,4) if expected_seconds else 0,
             "channels":totals if matched_buckets else None,
             "incoming_kwh":None,"outgoing_kwh":None,"residual_kwh":None}
    if matched_buckets:
        incoming=totals["pv1"]+totals["pv2"]+totals["grid_import_total"]+totals["battery_discharge_total"]
        outgoing=totals["load_energy_total"]+totals["grid_export_total"]+totals["battery_charge_total"]
        summary.update(incoming_kwh=incoming,outgoing_kwh=outgoing,residual_kwh=incoming-outgoing)
    return {"period":profile["period"],"date":profile["date"],"sources":profile["sources"],
            "state":"available" if matched_buckets else "no_matched_intervals",
            "aggregation_verified":False,"physical_loss_verified":False,
            "method":"exact_shared_counter_windows_primary_slot_1",
            "allocation_bounds":allocation_bounds_report(output,expected_seconds),
            "consumption":consumption_indicators(output,totals,matched_seconds),
            "summary":summary,"sampling":{"method":"maximum_observed_gap_within_matched_windows","continuity_verified":False,"channels":sampling},"shared_comparison":shared_stats,"buckets":output}


def bounded_site_counter_balance(day,period):
    """Separate GEN-inclusive gross counter report, no legacy rollup reuse."""
    from . import counter_estimates as ce
    from .counter_calendar import hourly_windows,site_counter_calendar
    from .paired_snapshot import physical_pair
    devices=parallel_registered_devices()
    if physical_pair(devices) is None:
        return {"state":"unavailable","method":"site_counter_calendar_v1",
                "reason":"unverified_physical_pair","scenarios":{},"aggregation_verified":False}
    calendar=profile_bounds(day,period)
    if period in ("month","year"):
        from . import daily_report_cache as cache
        path=cache.configured_path()
        if path is None:
            return {"state":"unavailable","method":"site_counter_calendar_v1",
                    "reason":"site_counter_ledger_not_configured","scenarios":{},
                    "aggregation_verified":False}
        signature,now=cache.site_ledger_signature(open_db,devices)
        report=cache.site_calendar_profile(path,day,period,calendar,profile_bounds,signature,now)
        g.read_cache_state="materialized_verified_site_counter_ledger"
        return report
    requests=[(slot,k) for slot in (1,2) for k in ce.SITE_COUNTERS]
    cutoff,results,errors=ce.load_estimates(open_db,None,devices,requests,
                                          hourly_windows(calendar),site_counters=True)
    report=site_counter_calendar(calendar,cutoff,results,errors)
    return {"period":period,"date":day.date().isoformat(),**report}


@app.get("/api/v1/energy/hour-boundaries")
def energy_hour_boundaries():
    """Day diagnostic: independent counter deltas, not a physical site total."""
    from .counter_boundary_reader import read_day, METHOD
    day,period=energy_profile_request()
    if period!="day":
        abort(400,description="Погодинні записи: виберіть добу")
    calendar=profile_bounds(day,"day")
    db=open_db()
    started=monotonic()
    try:
        with db.cursor() as c:
            c.execute("SET SESSION MAX_EXECUTION_TIME=1500")
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            c.execute("SELECT UTC_TIMESTAMP(6) AS cutoff")
            cutoff=c.fetchone()["cutoff"]
            def query(sql,args=()):
                if not sql.startswith("SELECT ") or monotonic()-started>8:
                    raise TimeoutError("Boundary archive read budget")
                c.execute(sql,args)
                return c.fetchall()
            devices=parallel_registered_devices(query)
            report=read_day(query,devices,calendar[0][0],calendar[-1][1],cutoff)
        return jsonify(serialize({"date":day.date().isoformat(),**report}))
    except (ValueError,TimeoutError,pymysql.MySQLError):
        LOGGER.warning("Hourly boundary inventory unavailable")
        return jsonify({"date":day.date().isoformat(),"method":METHOD,"state":"unavailable",
                        "reason":"archive_read_or_validation_unavailable","aggregation_verified":False})
    finally:
        try:db.rollback()
        finally:db.close()


@app.get("/api/v1/energy/balance")
def energy_balance():
    day,period=energy_profile_request()
    method=request.args.get("method")
    if method=="site-counter-v1":
        try:
            return jsonify(serialize(bounded_site_counter_balance(day,period)))
        except (TimeoutError,pymysql.MySQLError,ValueError):
            LOGGER.warning("Site counter balance unavailable")
            return jsonify({"state":"unavailable","method":"site_counter_calendar_v1",
                            "reason":"archive_read_or_budget_unavailable","scenarios":{},"aggregation_verified":False})
    if method in ("bounded-v1","calendar-v1","branch-calendar-v1"):
        from .counter_estimates import balance
        try:
            calendar=method in ("calendar-v1","branch-calendar-v1")
            if method=="branch-calendar-v1" and period=="day":
                cached=materialized_daily_report("energy",day)
                if cached is not None:return jsonify(cached)
            report=bounded_counter_profile(day,period,compare=True,calendar=calendar,branch_sum=method=="branch-calendar-v1")
            return jsonify(serialize(report if calendar else balance(report)))
        except (TimeoutError,pymysql.MySQLError,ValueError):
            LOGGER.warning("Bounded counter balance unavailable")
            return jsonify({"state":"unavailable","method":"bounded_linear_counter_boundary_v1",
                            "reason":"archive_read_or_budget_unavailable","buckets":[],"aggregation_verified":False})
    return jsonify(serialize(balance_report(build_energy_profile(day,period,compare_shared=True))))



BATTERY_COUNTERS=("battery_charge_total","battery_discharge_total")
BATTERY_STATS=("battery_soc","battery_soh","battery_temperature","battery_power","battery_voltage","battery_current")

def hourly_battery_sample_rows(device_id,buckets):
    """Indexed half-open UTC range; no repeated per-hour joins."""
    if not buckets:return []
    lo,hi=hourly_bounds(buckets)
    marks=",".join(["%s"]*len(BATTERY_STATS))
    return rows("WITH samples AS (SELECT TIMESTAMPDIFF(MICROSECOND,%s,m.observed_at_utc) DIV 3600000000 AS bucket,s.signal_key,CASE "
        "WHEN NOT (m.quality <=> 'good') THEN NULL "
        "WHEN s.signal_key='battery_soc' AND s.unit=%s AND m.value_decimal BETWEEN 0 AND 100 THEN m.value_decimal "
        "WHEN s.signal_key='battery_soh' AND s.unit='%%' AND m.ingest_source='rakurs_verified_decoder' AND m.value_decimal>0 AND m.value_decimal<=100 THEN m.value_decimal "
        "WHEN s.signal_key='battery_temperature' AND s.unit IN ('°C','°С') THEN m.value_decimal "
        "WHEN s.signal_key='battery_power' AND s.unit IN ('кВт','kW') THEN m.value_decimal "
        "WHEN s.signal_key='battery_voltage' AND s.unit IN ('В','V') AND m.value_decimal>=0 THEN m.value_decimal "
        "WHEN s.signal_key='battery_current' AND s.unit IN ('А','A') THEN m.value_decimal END AS v "
        "FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m ON m.device_id=%s AND m.signal_id=s.id "
        "AND m.observed_at_utc>=%s AND m.observed_at_utc<%s WHERE s.signal_key IN ("+marks+")) "
        "SELECT bucket,signal_key,COUNT(*) AS n,COUNT(v) AS valid_n,SUM(v) AS total,MIN(v) AS minimum,MAX(v) AS maximum "
        "FROM samples GROUP BY bucket,signal_key",(lo,"%",device_id,lo,hi,*BATTERY_STATS))


def battery_sample_rows(device_id,buckets):
    # Half-open buckets: a sample at midnight contributes to only one period.
    bounds=" UNION ALL ".join("SELECT %s AS bucket,CAST(%s AS DATETIME(6)) AS lo,CAST(%s AS DATETIME(6)) AS hi" for _ in buckets)
    args=tuple(x for i,(lo,hi,_,_) in enumerate(buckets) for x in (i,lo,hi))
    return rows("WITH bounds AS ("+bounds+"), samples AS ("
        "SELECT b.bucket,s.signal_key,CASE "
        "WHEN NOT (m.quality <=> 'good') THEN NULL "
        "WHEN s.signal_key='battery_soc' AND s.unit=%s AND m.value_decimal BETWEEN 0 AND 100 THEN m.value_decimal "
        "WHEN s.signal_key='battery_soh' AND s.unit='%%' AND m.ingest_source='rakurs_verified_decoder' AND m.value_decimal>0 AND m.value_decimal<=100 THEN m.value_decimal "
        "WHEN s.signal_key='battery_temperature' AND s.unit IN ('°C','°С') THEN m.value_decimal "
        "WHEN s.signal_key='battery_power' AND s.unit IN ('кВт','kW') THEN m.value_decimal "
        "WHEN s.signal_key='battery_voltage' AND s.unit IN ('В','V') AND m.value_decimal>=0 THEN m.value_decimal "
        "WHEN s.signal_key='battery_current' AND s.unit IN ('А','A') THEN m.value_decimal END AS v "
        "FROM bounds b CROSS JOIN rakurs_signals s STRAIGHT_JOIN rakurs_samples m "
        "ON m.device_id=%s AND m.signal_id=s.id AND m.observed_at_utc>=b.lo AND m.observed_at_utc<b.hi "
        "WHERE s.signal_key IN (%s,%s,%s,%s,%s,%s)) "
        "SELECT bucket,signal_key,COUNT(*) AS n,COUNT(v) AS valid_n,SUM(v) AS total,MIN(v) AS minimum,MAX(v) AS maximum "
        "FROM samples GROUP BY bucket,signal_key",args+("%",device_id)+BATTERY_STATS)


def battery_statistics(items):
    n=sum(int(r["n"]) for r in items)
    valid=[r for r in items if r["valid_n"]]
    count=sum(int(r["valid_n"]) for r in valid)
    return {"samples":n,"valid_samples":count,"invalid_samples":n-count,
            "mean":sum(r["total"] for r in valid)/count if count else None,
            "min":min(r["minimum"] for r in valid) if count else None,
            "max":max(r["maximum"] for r in valid) if count else None}


def battery_analytics_report(buckets,counters,measurements,capacity=None,source=None):
    expected_seconds=matched_seconds=0.
    matched=full=0
    charge=discharge=Decimal(0)
    output=[]
    for i,(lo,hi,label,local_key) in enumerate(buckets):
        expected_seconds+=(hi-lo).total_seconds()
        reads={k:profile_reading(counters.get((i,k)),lo,hi) for k in BATTERY_COUNTERS}
        a,b=(counter_window(reads[k]) for k in BATTERY_COUNTERS)
        state="missing_or_invalid"
        energy=None
        if a is not None and b is not None:
            if a[:2]!=b[:2] or not lo<=a[0]<a[1]<=hi:
                state="unaligned"
            else:
                seconds=(a[1]-a[0]).total_seconds()
                state="full" if a[:2]==(lo,hi) else "partial"
                matched+=1;full+=int(state=="full");matched_seconds+=seconds
                charge+=a[2];discharge+=b[2]
                energy={"first_at":a[0],"last_at":a[1],"seconds":seconds,"charge_kwh":a[2],
                        "discharge_kwh":b[2],"throughput_kwh":a[2]+b[2],"net_charge_kwh":a[2]-b[2]}
        output.append({"start":lo,"end":hi,"label":label,"local_key":local_key,
                       "state":state,"counters":reads,"energy":energy,
                       "statistics":{k:battery_statistics([measurements[(i,k)]] if (i,k) in measurements else []) for k in BATTERY_STATS}})
    stats={k:battery_statistics([r for (i,key),r in measurements.items() if key==k]) for k in BATTERY_STATS}
    throughput=charge+discharge
    activity={"charge_only":0,"discharge_only":0,"both":0,"idle":0}
    excluded={"missing_or_invalid":0,"unaligned":0}
    for item in output:
        energy=item["energy"]
        if energy is None:
            excluded[item["state"]]+=1
            continue
        charging=energy["charge_kwh"]>0
        discharging=energy["discharge_kwh"]>0
        activity["both" if charging and discharging else "charge_only" if charging else "discharge_only" if discharging else "idle"]+=1
    hours=Decimal(str(matched_seconds))/3600 if matched_seconds else None
    operation={"interval_counts":activity,"excluded":excluded,
               "mean_charge_kw":charge/hours if hours else None,
               "mean_discharge_kw":discharge/hours if hours else None,
               "mean_throughput_kw":throughput/hours if hours else None}
    summary={"matched_intervals":matched,"full_intervals":full,"expected_intervals":len(buckets),
             "matched_seconds":matched_seconds,"expected_seconds":expected_seconds,
             "coverage_pct":round(100*matched_seconds/expected_seconds,4) if expected_seconds else 0,
             "charge_kwh":charge if matched else None,"discharge_kwh":discharge if matched else None,
             "throughput_kwh":throughput if matched else None,"net_charge_kwh":charge-discharge if matched else None,
             "equivalent_full_cycles":throughput/(2*capacity) if matched and capacity is not None else None,
             "discharge_to_charge_pct":100*discharge/charge if matched and charge>0 else None,
             "statistics":stats}
    return {"state":"available" if matched or any(v["valid_samples"] for v in stats.values()) else "no_data",
            "source":source,"source_slot":1,"capacity_kwh":capacity,"summary":summary,"buckets":output,
            "operation":operation,
            "physical_efficiency_verified":False,"physical_capacity_verified":False,
            "counter_scope":"single_device_report","aggregation_verified":False,
            "system_equivalent_full_cycles":None,
            "method":"matched_counter_windows_and_unweighted_sample_statistics"}


def battery_counter_comparison(primary, secondary):
    """Keep the two reports independent. Equal or unequal deltas alone cannot
    prove physical topology. Never add independently bounded windows."""
    keys=("charge_kwh","discharge_kwh","throughput_kwh","matched_intervals",
          "matched_seconds","coverage_pct")
    def summary(report):
        return {"source":report["source"],"source_slot":report["source_slot"],
                **{k:report["summary"][k] for k in keys}}
    result={"state":"unavailable","aggregation_verified":False,
            "system_charge_kwh":None,"system_discharge_kwh":None,
            "system_equivalent_full_cycles":None,
            "primary":summary(primary),"secondary":None,
            "comparable_intervals":0,"identical_boundary_intervals":0,
            "max_boundary_skew_seconds":None}
    if secondary is None:
        return result
    result["secondary"]=summary(secondary)
    if not primary["summary"]["matched_intervals"] or not secondary["summary"]["matched_intervals"]:
        return result
    result["state"]="independent_reports"
    second={b["local_key"]:b for b in secondary["buckets"]}
    for a in primary["buckets"]:
        b=second.get(a["local_key"])
        x,y=a.get("energy"),b.get("energy") if b else None
        if not x or not y or max(x["first_at"],y["first_at"])>=min(x["last_at"],y["last_at"]):
            continue
        skew=max(abs((x["first_at"]-y["first_at"]).total_seconds()),
                 abs((x["last_at"]-y["last_at"]).total_seconds()))
        result["comparable_intervals"]+=1
        result["identical_boundary_intervals"]+=int(skew==0)
        old=result["max_boundary_skew_seconds"]
        result["max_boundary_skew_seconds"]=skew if old is None else max(old,skew)
    return result


@app.get("/api/v1/battery/profile")
def battery_engineering_profile():
    from .battery_profile import public_profile
    return jsonify(public_profile())


def battery_period_rollup_view(devices,day,period,capacity,detail_state="not_requested"):
    """Bounded net estimate from the existing daily cache, no raw history scan.

    The full eight-stream rollup has a different support from the independent
    battery-only daily estimate and from gross branch counter increments.
    """
    from .energy_period_api import load_period
    from .energy_period_rollup import utc_midnight, utc_value
    from datetime import date as calendar_date
    base={"period":period,"date":day.date().isoformat(),"method":"battery_period_rollup_view_v1",
          "counter_scope":"not_included","statistics_scope":"not_included",
          "detail_state":detail_state,"aggregation_verified":False,
          "physical_efficiency_verified":False,"physical_capacity_verified":False,
          "capacity_kwh":capacity,"capacity_basis":"explicit_soc_0_100_scenario" if capacity is not None else None}
    try:
        net=load_period(open_db,devices,day.date(),period,capacity)
        rows=[]
        for row in net["days"]:
            d=calendar_date.fromisoformat(row["date"])
            lo=utc_midnight(d)
            hi=min(utc_midnight(d+timedelta(days=1)),utc_value(net["last"]))
            elapsed=row["elapsed_seconds"]
            covered=row["covered_seconds"]
            ok=row["state"]=="estimated"
            rows.append({**row,"start":lo,"end":hi,
                         "coverage_state":("full" if covered==elapsed else "partial") if ok else row["state"],
                         "net_charge_kwh":row.get("net_charge_kwh") if ok else None,
                         "net_discharge_kwh":row.get("net_discharge_kwh") if ok else None})
        return {**base,"state":net["state"],"common_energy_estimate":net,"daily_rows":rows}
    except (TimeoutError,pymysql.MySQLError,ValueError,ArithmeticError,KeyError,TypeError):
        LOGGER.warning("Stored battery period estimate unavailable")
        return {**base,"state":"unavailable","reason":"rollup_read_or_budget_unavailable",
                "common_energy_estimate":None,"daily_rows":[]}


@app.get("/api/v1/battery/analytics")
def battery_analytics():
    day,period=energy_profile_request()
    raw=request.args.get("capacity_kwh","")
    try:
        capacity=Decimal(raw) if raw else None
        if capacity is not None and (not capacity.is_finite() or not Decimal("0.01")<=capacity<=Decimal(10000)):
            raise ValueError("capacity")
    except (ValueError,ArithmeticError):
        abort(400,description="Некоректна ємність АКБ")
    buckets=profile_bounds(day,period)
    devices=parallel_registered_devices()
    if request.args.get("rollup_only")=="1":
        if period not in ("month","year"):
            abort(400,description="Добовий Rollup-звіт доступний лише для місяця або року")
        return jsonify(serialize(battery_period_rollup_view(devices,day,period,capacity)))
    primary=next((d for d in devices if d["slot_no"]==1),None)
    counters={}
    samples={}
    branch=request.args.get("method")=="branch-calendar-v1"
    counter_read=hourly_counter_rows if period=="day" else profile_counter_rows
    try:
        if primary:
            sample_read=hourly_battery_sample_rows if period=="day" else battery_sample_rows
            if not branch:counters={(int(r["bucket"]),r["signal_key"]):r for r in counter_read(primary["id"],BATTERY_COUNTERS,buckets)}
            samples={(int(r["bucket"]),r["signal_key"]):r for r in sample_read(primary["id"],buckets)}
    except (TimeoutError,pymysql.MySQLError):
        if branch and period!="day" and request.args.get("net")=="1":
            return jsonify(serialize(battery_period_rollup_view(devices,day,period,capacity,"statistics_unavailable")))
        raise
    report=battery_analytics_report(buckets,counters,samples,capacity,primary["device_key"] if primary else None)
    if branch:
        from . import counter_estimates as ce
        from .counter_calendar import hourly_windows,battery_branch_calendar
        try:
            hours=hourly_windows(buckets)
            cutoff,estimates,errors=ce.load_estimates(open_db,None,devices,
                [(slot,k) for slot in (1,2) for k in BATTERY_COUNTERS],hours)
            gross=battery_branch_calendar(buckets,estimates,errors,capacity,cutoff=cutoff)
            gross["summary"]["statistics"]=report["summary"]["statistics"]
            gross["statistics_source_slot"]=1
            gross["statistics_source"]=report["source"]
            for b,stats in zip(gross["buckets"],report["buckets"]):b["statistics"]=stats["statistics"]
            report=gross
        except (TimeoutError,pymysql.MySQLError):
            LOGGER.warning("Branch battery counter report unavailable")
            if period!="day" and request.args.get("net")=="1":
                return jsonify(serialize(battery_period_rollup_view(devices,day,period,capacity,"counter_unavailable")))
            return jsonify({"state":"unavailable","counter_scope":"branch_gross_sum","buckets":[],"aggregation_verified":False})
    elif request.args.get("compare")=="1":
        secondary=next((d for d in devices if d["slot_no"]==2 and primary
                        and d["id"]!=primary["id"]),None)
        other=None
        if secondary:
            other_counters={(int(r["bucket"]),r["signal_key"]):r
                            for r in counter_read(secondary["id"],BATTERY_COUNTERS,buckets)}
            other=battery_analytics_report(buckets,other_counters,{},None,secondary["device_key"])
            other["source_slot"]=2
        report["counter_comparison"]=battery_counter_comparison(report,other)
    if request.args.get("net")=="battery-v1":
        from .energy_net_analytics import load_day
        try:
            if period!="day":
                report["battery_net_estimate"]={"state":"unavailable","reason":"daily_window_required",
                                               "method":"battery_two_branch_net_v1"}
            else:
                report["battery_net_estimate"]=load_day(open_db,devices,buckets[0][0],buckets[-1][1],
                                                         capacity,battery_only=True,
                                                         counter_hours=report["buckets"] if branch else None)
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
            LOGGER.warning("Independent battery estimate unavailable")
            report["battery_net_estimate"]={"state":"unavailable","reason":"archive_read_or_budget_unavailable",
                                           "method":"battery_two_branch_net_v1"}
    if request.args.get("net")=="1":
        from .energy_net_analytics import load_day, unavailable
        try:
            if period=="day":
                report["common_energy_estimate"]=load_day(
                    open_db,devices,buckets[0][0],buckets[-1][1],capacity)
            else:
                from .energy_period_api import load_period
                report["common_energy_estimate"]=load_period(
                    open_db,devices,day.date(),period,capacity)
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
            LOGGER.warning("Common energy estimate unavailable")
            report["common_energy_estimate"]=unavailable("archive_read_or_budget_unavailable")
    report["capacity_basis"]="explicit_soc_0_100_scenario" if capacity is not None else None
    return jsonify(serialize({"period":period,"date":day.date().isoformat(),**report}))



# Advisory-only planning. No settings changes, live control or implicit forecast.
NIGHT_HISTORY_DAYS=7
NIGHT_MIN_HISTORY=3

def night_history_bounds(day,today,*,days=NIGHT_HISTORY_DAYS):
    # Completed local calendar days only; no look-ahead on historical scenarios.
    cutoff=min(day.date(),today)
    history=[]
    if days not in (7,14,30):raise ValueError("Invalid history days")
    for n in range(days,0,-1):
        d=datetime.combine(cutoff-timedelta(days=n),datetime.min.time())
        history.extend(profile_bounds(d,"day"))
    return history


def night_history_profile(day,buckets,primary,today,preloaded=None):
    from statistics import median
    history=night_history_bounds(day,today)
    records={}
    if preloaded is not None:
        records=preloaded
    elif primary:
        for r in hourly_counter_rows(primary["id"],["load_energy_total"],history):
            records[int(r["bucket"])]=r
    zone=ZoneInfo("Europe/Kyiv")
    def key(stamp):
        local=stamp.replace(tzinfo=timezone.utc).astimezone(zone)
        return local.hour,local.fold
    groups={}
    for i,(lo,hi,_,_) in enumerate(history):
        r=profile_reading(records.get(i),lo,hi)
        w=counter_window(r)
        if r["status"]=="full" and w is not None and w[:2]==(lo,hi):
            groups.setdefault(key(lo),[]).append(w[2])
    out=[]
    for lo,hi,label,local_key in buckets:
        values=groups.get(key(lo),[])
        out.append({"start":lo,"end":hi,"label":label,"local_key":local_key,
                    "history_samples":len(values),"load_kwh":float(median(values)) if len(values)>=NIGHT_MIN_HISTORY else None})
    return out


def night_plan(hours,params):
    """Backward minimum-energy envelope, followed by a forward SOC scenario.

    AC load and PV are compared on each one-hour interval. Efficiencies convert
    between AC energy and usable stored energy. No intrahour or BMS guarantee.
    """
    capacity=params["capacity_kwh"]
    reserve=capacity*params["reserve_soc"]/100
    initial=capacity*params["initial_soc"]/100
    ec,ed=params["charge_efficiency"],params["discharge_efficiency"]
    base={"parameters":params,"physical_limits_verified":False,"control_commands":False,
          "history_days":NIGHT_HISTORY_DAYS,"minimum_history_samples":NIGHT_MIN_HISTORY}
    if not hours or any(h["load_kwh"] is None or h["pv_kwh"] is None for h in hours):
        return {**base,"state":"insufficient_data","hours":hours,"summary":None}
    required=reserve
    maximum_required=reserve
    envelopes=[]
    for h in reversed(hours):
        demand=h["load_kwh"]*params["load_factor"]-h["pv_kwh"]
        required=max(reserve,required+demand/ed) if demand>=0 else max(reserve,required+demand*ec)
        maximum_required=max(maximum_required,required)
        envelopes.append(required)
    feasible_capacity=maximum_required<=capacity+1e-9
    target=min(capacity,max(initial,required))
    grid_required=max(0.,target-initial)/ec
    grid_available=params["grid_charge_kw"]*params["charge_hours"]
    grid_charge=min(grid_required,grid_available)
    energy=min(capacity,initial+grid_charge*ec)
    start_energy=energy
    trajectory=[]
    unserved=spill=0.
    for h,needed in zip(hours,reversed(envelopes)):
        load=h["load_kwh"]*params["load_factor"]
        net=h["pv_kwh"]-load
        if net>=0:
            added=min(net*ec,capacity-energy)
            excess=max(0.,net-added/ec)
            energy+=added
            shortfall=0.
        else:
            used=min(max(0.,energy-reserve),-net/ed)
            energy-=used
            shortfall=max(0.,-net-used*ed)
            excess=0.
        unserved+=shortfall;spill+=excess
        trajectory.append({**h,"scenario_load_kwh":load,"required_start_soc":100*needed/capacity,
                           "end_soc":100*energy/capacity,"grid_support_kwh":shortfall,"excess_pv_kwh":excess})
    feasible_window=grid_required<=grid_available+1e-9
    feasible=feasible_capacity and feasible_window and initial+grid_charge*ec>=reserve-1e-9 and unserved<=1e-8
    return {**base,"state":"feasible_scenario" if feasible else "grid_support_required",
            "summary":{"minimum_start_soc":100*required/capacity,"maximum_required_soc":100*maximum_required/capacity,
                       "target_soc":100*target/capacity,"achievable_start_soc":100*start_energy/capacity,
                       "grid_charge_required_kwh":grid_required,"grid_charge_possible_kwh":grid_charge,
                       "grid_charge_budget_kwh":grid_available,"capacity_feasible":feasible_capacity,
                       "window_feasible":feasible_window,"load_kwh":sum(h["load_kwh"]*params["load_factor"] for h in hours),
                       "pv_kwh":sum(h["pv_kwh"] for h in hours),"grid_support_kwh":unserved,
                       "excess_pv_kwh":spill,"end_soc":100*energy/capacity},"hours":trajectory}


@app.get("/api/v1/battery/night-plan")
def battery_night_plan():
    import math
    from .pv_forecast import peek_forecast, planning_energy
    day,period=energy_profile_request()
    site=request.args.get("method")=="site-plan-v1"
    def number(key,lo,hi,default=None):
        v=float(request.args.get(key,default))
        if not math.isfinite(v) or not lo<=v<=hi:raise ValueError(key)
        return v
    try:
        if period!="day":raise ValueError("period")
        params={"capacity_kwh":number("capacity_kwh",.01,10000),
                "initial_soc":number("initial_soc",0,100),"reserve_soc":number("reserve_soc",0,100),
                "charge_efficiency":number("charge_efficiency",.5,1,.95),
                "discharge_efficiency":number("discharge_efficiency",.5,1,.95),
                "grid_charge_kw":number("grid_charge_kw",0,40 if site else 1000),"charge_hours":number("charge_hours",0,24),
                "load_factor":number("load_factor",1,3,1.2),"start_hour":number("start_hour",0,23,6)}
        if params["start_hour"]%1:raise ValueError("start_hour")
        mode=request.args.get("pv_mode","zero")
        if mode not in (("zero","manual","cached","hourly") if site else ("zero","manual","cached")):raise ValueError("pv_mode")
        params["pv_mode"]=mode
        zone=ZoneInfo("Europe/Kyiv")
        buckets=[b for b in profile_bounds(day,"day") if b[0].replace(tzinfo=timezone.utc).astimezone(zone).hour>=params["start_hour"]]
        if site:
            horizon=number("horizon_hours",1,48,24)
            history_days=number("history_days",7,30,7)
            if horizon%1 or history_days not in (7,14,30):raise ValueError("planning window")
            params.update(horizon_hours=int(horizon),history_days=int(history_days),
                battery_charge_limit_kw=number("battery_charge_limit_kw",0,40),
                battery_discharge_limit_kw=number("battery_discharge_limit_kw",0,40),
                pv_dc_to_ac_efficiency=number("pv_dc_to_ac_efficiency",.5,1,.95))
            if "missing_load_kw" in request.args:
                params["missing_load_kw"]=number("missing_load_kw",0,40)
            if not buckets:raise ValueError("Empty local start hour")
            for n in (1,2,3):
                if len(buckets)>=horizon:break
                buckets.extend(profile_bounds(day+timedelta(days=n),"day"))
            buckets=buckets[:int(horizon)]
            from .battery_planning import parse_hour_values,parse_grid_windows
            params["tou_reference"]=request.args.get("tou_reference","0")
            if params["tou_reference"] not in ("0","1"):raise ValueError("tou_reference")
            params["load_history_mode"]=request.args.get("load_history_mode","counter")
            if params["load_history_mode"] not in ("counter","common_rollup"):raise ValueError("load_history_mode")
            params["grid_windows"]=parse_grid_windows(request.args.get("grid_windows",""),len(buckets))
            params["hourly_load"]=parse_hour_values(request.args.get("hourly_load",""),len(buckets),40)
            if mode=="hourly":
                params["hourly_pv"]=parse_hour_values(request.args.get("hourly_pv",""),len(buckets),100)
            elif request.args.get("hourly_pv"):
                raise ValueError("Hourly PV requires hourly mode")
        if mode=="manual":
            params["manual_pv_kwh"]=number("manual_pv_kwh",0,10000)
            params["pv_first_hour"]=number("pv_first_hour",0,23,8)
            params["pv_last_hour"]=number("pv_last_hour",1,24,16)
            if params["pv_first_hour"]%1 or params["pv_last_hour"]%1 or params["pv_first_hour"]>=params["pv_last_hour"]:
                raise ValueError("manual PV window")
            solar_hours=[b[0] for b in buckets if params["pv_first_hour"]<=b[0].replace(tzinfo=timezone.utc).astimezone(zone).hour<params["pv_last_hour"]]
            if not solar_hours:raise ValueError("manual PV window outside horizon")
    except (ValueError,TypeError,OverflowError):
        abort(400,description="Некоректні параметри нічного заряджання")
    now=datetime.now(timezone.utc)
    devices=parallel_registered_devices()
    primary=next((d for d in devices if d["slot_no"]==1),None)
    branch=site or request.args.get("method")=="branch-calendar-v1"
    load_signature=None
    history_state="not_requested"
    if site and len(params["hourly_load"])==len(buckets):
        # A fully manual scenario does not read the historical archive.
        hours=[{"start":lo,"end":hi,"load_kwh":None,"history_samples":0} for lo,hi,*_ in buckets]
    elif site and params["load_history_mode"]=="common_rollup":
        from .common_load_profile import read_planning_profile
        cutoff=min(day.date(),now.astimezone(zone).date())
        try:
            hours,load_signature=read_planning_profile(open_db,devices,buckets,cutoff,params["history_days"],NIGHT_MIN_HISTORY)
            history_state="available" if any(h["load_kwh"] is not None for h in hours) else "insufficient_coverage"
        except (TimeoutError,pymysql.MySQLError,ValueError,ArithmeticError,KeyError,TypeError):
            history_state="unavailable"
            hours=[{"start":lo,"end":hi,"load_kwh":None,"history_samples":0} for lo,hi,*_ in buckets]
    elif branch:
        from . import counter_estimates as ce
        from .counter_calendar import branch_night_history
        history=night_history_bounds(day,now.astimezone(zone).date(),days=params["history_days"]) if site else night_history_bounds(day,now.astimezone(zone).date())
        try:
            cutoff,estimates,errors=ce.load_estimates(open_db,None,devices,
                [(slot,"load_energy_total") for slot in (1,2)],history,
                **({"site_counters":True} if site else {}))
        except (TimeoutError,pymysql.MySQLError,ValueError):
            estimates,errors={},{"archive":"unavailable"}
        hours=branch_night_history(history,buckets,estimates,errors,NIGHT_MIN_HISTORY)
    else:
        hours=night_history_profile(day,buckets,primary,now.astimezone(zone).date())
    if site:
        for index,h in enumerate(hours):
            h["load_source"]=("common_rollup_history" if params["load_history_mode"]=="common_rollup" else "joint_counter_history") if h["load_kwh"] is not None else "missing_history"
            if index in params["hourly_load"]:
                h["load_kwh"]=params["hourly_load"][index]
                h["load_source"]="explicit_hourly_override"
            elif h["load_kwh"] is None and "missing_load_kw" in params:
                h["load_kwh"]=params["missing_load_kw"]
                h["load_source"]="explicit_manual_assumption"
    updated=None
    forecast={}
    if mode=="cached":
        forecast=peek_forecast(now.timestamp(),planning=True) if site else peek_forecast(now.timestamp())
        updated=forecast.get("updated_at_utc")
        predictions=planning_energy(forecast)
        # Do not silently treat an unknown model boundary as AC or DC.
        if site and forecast.get("power_scope")!="dc_pv_potential":
            predictions={}
        for h in hours:
            stamp=h["start"].replace(tzinfo=timezone.utc).isoformat().replace("+00:00","Z")
            h["pv_kwh"]=predictions.get(stamp)
    elif mode=="manual":
        for h in hours:h["pv_kwh"]=params["manual_pv_kwh"]/len(solar_hours) if h["start"] in solar_hours else 0.
    elif mode=="hourly":
        for index,h in enumerate(hours):
            h["pv_kwh"]=params["hourly_pv"].get(index)
    else:
        for h in hours:h["pv_kwh"]=0.
    if site:
        from .battery_planning import plan
        params["pv_input_scope"]={"zero":"zero","manual":"manual_ac_equivalent","hourly":"manual_ac_equivalent","cached":"dc_pv_potential"}[mode]
        report=plan(hours,params)
        from .battery_planning import compare_tou_reference, forecast_input_diagnostics
        tou={"state":"not_requested","schedule_verified":False,"grid_availability_verified":False,"control_commands":False}
        if params["tou_reference"]=="1":
            try:
                tou=compare_tou_reference(report["hours"],tou_archive_report())
            except (TimeoutError,pymysql.MySQLError,ValueError,ArithmeticError,KeyError,TypeError):
                tou={"state":"unavailable","schedule_verified":False,"grid_availability_verified":False,"control_commands":False}
        forecast_state=forecast.get("state") if mode=="cached" else "not_requested"
        if mode=="cached" and forecast_state=="available" and forecast.get("power_scope")!="dc_pv_potential":
            forecast_state="incompatible_power_scope"
        return jsonify(serialize({"date":day.date().isoformat(),"forecast_updated_at_utc":updated,
            "forecast_state":forecast_state,"tou_reference":tou,
            "forecast_input_diagnostics":forecast_input_diagnostics(hours,forecast,forecast_state),
            "forecast_planning_lookahead_hours":forecast.get("planning_lookahead_hours"),
            "load_history_mode":params["load_history_mode"],"load_history_state":history_state if params["load_history_mode"]=="common_rollup" else "counter_history",
            "load_source_signature":load_signature,
            "input_coverage":{"history_hours":sum(h["load_source"] in ("joint_counter_history","common_rollup_history") for h in hours),
                              "manual_load_hours":sum(h["load_source"] in ("explicit_manual_assumption","explicit_hourly_override") for h in hours),
                              "missing_load_hours":sum(h["load_kwh"] is None for h in hours),
                              "missing_pv_hours":sum(h["pv_kwh"] is None for h in hours)},
            "forecast_model_basis":forecast.get("model_basis"),"forecast_power_scope":forecast.get("power_scope"),
            "forecast_orientation_state":forecast.get("orientation_state"),"history_days":params["history_days"],
            "minimum_history_samples":NIGHT_MIN_HISTORY,"counter_scope":"common_eight_stream_estimate" if params["load_history_mode"]=="common_rollup" else "branch_gross_sum_hypothesis",
            "source_slots":[1,2],**report}))
    return jsonify(serialize({"date":day.date().isoformat(),"forecast_updated_at_utc":updated,
            "forecast_model_basis":forecast.get("model_basis"),"forecast_power_scope":forecast.get("power_scope"),
            "forecast_orientation_state":forecast.get("orientation_state"),
            "source":None if branch else primary["device_key"] if primary else None,
            **({"counter_scope":"branch_gross_sum","physical_scope_verified":False,"aggregation_verified":False,"source_slots":[1,2]} if branch else {}),**night_plan(hours,params)}))




# V62 screening thresholds, not manufacturer limits or fault diagnoses.
ANOMALY_RULES={
    "balance_residual":{"absolute":Decimal("0.5"),"relative":Decimal("0.10"),"unit":"kWh"},
    "shared_counter_difference":{"absolute":Decimal("0.1"),"relative":Decimal("0.05"),"unit":"kWh"},
    "mppt_power_residual":{"absolute":Decimal("0.2"),"relative":Decimal("0.10"),"unit":"kW"},
    "pv_sum_residual":{"absolute":Decimal("0.3"),"relative":Decimal("0.10"),"unit":"kW"},
    "pv_pair_difference":{"absolute":Decimal("1"),"relative":Decimal("0.50"),"unit":"kW"},
    "soc_pair_difference":{"absolute":Decimal("5"),"relative":Decimal("0"),"unit":"percentage_points"},
    "load_above_history":{"absolute":Decimal("1"),"relative":Decimal("1"),"unit":"kWh"},
}
ANOMALY_SAMPLE_KEYS=(*INVERTER_ANALYTICS_KEYS,"battery_soc")

def anomaly_sample_rows(devices,start,end):
    return analytics_sample_rows(devices,ANOMALY_SAMPLE_KEYS,start,end)


def anomaly_diagnostic_context(topology, observation, cutoff):
    """A topology-aware screening context, not a physical fault classifier."""
    configured=isinstance(topology,dict) and topology.get("state")=="configured"
    trackers={}
    kwp={}
    planes=[]
    if configured:
        inputs=topology.get("trackers")
        if not isinstance(inputs,list) or len(inputs)!=4:
            inputs=[]
        for t in inputs:
            if not isinstance(t,dict) or any(type(t.get(k)) is not int for k in ("slot","mppt","strings")):
                continue
            if t["strings"] in (0,1,2):
                trackers[t["slot"],t["mppt"]]=t["strings"]>0
        for inv in topology.get("inverters",[]):
            value=Decimal(str(inv["kwp"]))
            if value.is_finite() and value>0:kwp[int(inv["slot"])]=value
        planes=[{k:p[k] for k in ("plane","tilt","azimuth","kwp") if k in p} for p in topology.get("planes",[])]
        configured=(set(trackers)=={(1,1),(1,2),(2,1),(2,2)} and set(kwp)=={1,2}
                    and {slot for (slot,n),active in trackers.items() if active}=={1,2})
    return {"cutoff":cutoff,"configured":configured,"trackers":trackers if configured else {},
            "kwp":kwp if configured else {},"planes":planes if configured else [],
            "orientation_state":topology.get("orientation_state") if configured else None,
            "telemetry":observation}


# P3 register steps are 1 W, 0.1 V and 0.1 A. Nearest-step rounding
# is a diagnostic hypothesis, not a measurement accuracy specification.
_MPPT_HALF_STEP=Decimal("0.05")
_MPPT_HALF_WATT=Decimal("0.5")
_MPPT_FLOOR_KW=Decimal("0.1")


def mppt_rounding_gap_w(p_kw,u,a):
    """Minimum distance between the P and U*I intervals, or unknown for off-grid values."""
    watts=p_kw*1000
    if watts%1 or u%Decimal("0.1") or a%Decimal("0.1"):
        return None
    low=max(0,u-_MPPT_HALF_STEP)*max(0,a-_MPPT_HALF_STEP)
    high=(u+_MPPT_HALF_STEP)*(a+_MPPT_HALF_STEP)
    return max(Decimal(0),watts-_MPPT_HALF_WATT-high,low-watts-_MPPT_HALF_WATT)


def mppt_diagnostic_counts(slot,n):
    return dict(slot=slot,mppt=n,complete=0,partial=0,zero_power=0,zero_current=0,
                zero_current_positive_power=0,zero_power_positive_current=0,
                outside_rounding=0,off_grid=0,screened=0,over_threshold=0,peak=None)


def update_mppt_diagnostic(row,stamp,p,u,a,delta,threshold):
    row["complete"]+=1
    row["zero_power"]+=p==0
    row["zero_current"]+=a==0
    row["zero_current_positive_power"]+=a==0 and p>0
    row["zero_power_positive_current"]+=p==0 and a>0
    gap=mppt_rounding_gap_w(p,u,a)
    row["off_grid"]+=gap is None
    row["outside_rounding"]+=gap is not None and gap>0
    if threshold is not None:
        row["screened"]+=1
        row["over_threshold"]+=abs(delta)>threshold
    if row["peak"] is None or abs(delta)>abs(row["peak"]["residual_kw"]):
        row["peak"]=dict(at=stamp,power_kw=p,voltage_v=u,current_a=a,
                         residual_kw=delta,rounding_gap_w=gap,threshold_kw=threshold)


def anomaly_report(profile,devices,samples,history,aligned=False,context=None):
    """Group observations per rule/channel/hour. Missing tests never imply normality."""
    from bisect import bisect_right
    buckets=profile["buckets"]
    starts=[b["start"] for b in buckets]
    slots={int(d["slot_no"]):d for d in devices}
    by_id={d["id"]:int(d["slot_no"]) for d in devices}
    events={}
    evaluated={}
    cutoff=context["cutoff"] if context is not None else None
    normalized=[]
    def tested(rule):
        evaluated[rule]=evaluated.get(rule,0)+1
    def record(rule,category,index,slot,key,stamp,value=None,threshold=None,reference=None):
        if not 0<=index<len(buckets):return
        identity=(index,rule,slot,key)
        event=events.get(identity)
        if event is None:
            b=buckets[index]
            events[identity]={"rule":rule,"category":category,"slot":slot,"signal_key":key,
                "device_key":slots.get(slot,{}).get("device_key"),"start":b["start"],"end":b["end"],
                "local_key":b["local_key"],"first_at":stamp,"last_at":stamp,"peak_at":stamp,
                "count":1,"value":value,"threshold":threshold,"reference":reference}
        else:
            event["count"]+=1
            event["first_at"]=min(event["first_at"],stamp)
            event["last_at"]=max(event["last_at"],stamp)
            if value is not None and (event["value"] is None or abs(value)>abs(event["value"])):
                event.update(value=value,threshold=threshold,reference=reference,peak_at=stamp)
    def check(rule,category,index,slot,key,stamp,value,reference):
        tested(rule)
        p=ANOMALY_RULES[rule]
        threshold=max(p["absolute"],p["relative"]*abs(reference))
        if abs(value)>threshold:
            record(rule,category,index,slot,key,stamp,value,threshold,reference)
        return threshold
    balance=balance_report(profile)
    baseline={h["start"]:h for h in history}
    for i,(b,computed) in enumerate(zip(buckets,balance["buckets"])):
        # A complete-hour counter test cannot run against an unfinished hour.
        if cutoff is not None and b["end"]>cutoff:continue
        for slot,channels in ((1,b["channels"]),(2,b.get("secondary_shared",{}))):
            for key,r in channels.items():
                if slot==1 and key=="pv2":actual_slot=2
                elif slot==1 and key=="pv1":actual_slot=1
                else:actual_slot=slot
                signal="pv_energy_total" if key in ("pv1","pv2") else key
                if r.get("status") not in ("missing",None):
                    tested("counter_quality")
                if r.get("status") in ("reset","invalid") and r.get("last_at") is not None:
                    record("counter_"+r["status"],"data_quality",i,actual_slot,signal,r["last_at"])
        bal=computed["balance"]
        if bal and computed["state"]=="full":
            check("balance_residual","consistency",i,None,None,bal["last_at"],bal["residual_kwh"],
                  max(bal["incoming_kwh"],bal["outgoing_kwh"]))
        for key,r in computed["shared_comparison"].items():
            if r["state"] in ("aligned","different"):
                a=b["channels"][key]
                c=b["secondary_shared"][key]
                check("shared_counter_difference","consistency",i,2,key,r["last_at"],r["delta"],
                      max(a["value"],c["value"]))
        load=b["channels"].get("load_energy_total",{})
        reference=baseline.get(b["start"],{}).get("load_kwh")
        if load.get("status")=="full" and counter_window(load) is not None and reference is not None:
            tested("load_above_history")
            ref=Decimal(str(reference))
            delta=Decimal(str(load["value"]))-ref
            threshold=max(ANOMALY_RULES["load_above_history"]["absolute"],ref)
            if delta>threshold:
                record("load_above_history","observation",i,1,"load_energy_total",load["last_at"],delta,threshold,ref)
    frames={}
    conflicts=set()
    invalid=0
    sample_state="sample_limit" if samples is None else "available" if samples else "no_data"
    for row in samples or []:
        stamp=row["t"]
        if cutoff is not None and stamp>cutoff:continue
        i=bisect_right(starts,stamp)-1
        slot=by_id.get(row["device_id"])
        key=row["signal_key"]
        if slot is None or key not in ANOMALY_SAMPLE_KEYS or not 0<=i<len(buckets) or stamp>=buckets[i]["end"]:
            continue
        if key=="battery_soc":
            try:
                v=Decimal(str(row["v"]))
                if row["unit"]!="%" or not v.is_finite() or not 0<=v<=100:v=None
            except (ValueError,ArithmeticError):v=None
        else:
            v=inverter_sample_value(key,row["unit"],row["v"])
        tested("sample_quality")
        if v is None:
            invalid+=1
            record("sample_invalid","data_quality",i,slot,key,stamp)
        elif insert_exact_sample(frames,conflicts,stamp,slot,key,v):
            record("sample_conflict","data_quality",i,slot,key,stamp)
    # Legacy callers retain their two-input comparison. Context diagnostics
    # require the complete installed set at the same device timestamp.
    inputs={slot:tuple(n for n in (1,2) if context is None or
                       (context["configured"] and context["trackers"].get((slot,n),False)))
            for slot in slots}
    tracker_stats={(slot,n):mppt_diagnostic_counts(slot,n) for slot in slots for n in inputs[slot]
                   if context is not None}
    sums={slot:dict(slot=slot,inputs=list(ns),complete=0,incomplete=0,screened=0,over_threshold=0)
          for slot,ns in inputs.items() if ns and context is not None}
    for stamp,f in sorted(frames.items()):
        i=bisect_right(starts,stamp)-1
        for slot,ns in inputs.items():
            if not ns:continue
            powers=[]
            for n in ns:
                prefix=f"pv{n}_"
                p,u,a=(f.get((slot,prefix+k)) for k in ("power","voltage","current"))
                if p is not None:powers.append(p)
                stats=tracker_stats.get((slot,n))
                if None in (p,u,a):
                    if stats is not None and (p,u,a)!=(None,None,None):
                        stats["partial"]+=1
                    continue
                calculated=u*a/1000
                reference=max(p,calculated)
                threshold=None
                if reference>=_MPPT_FLOOR_KW:
                    threshold=check("mppt_power_residual","consistency",i,slot,prefix+"power",stamp,p-calculated,reference)
                if stats is not None:
                    update_mppt_diagnostic(stats,stamp,p,u,a,p-calculated,threshold)
            pv=f.get((slot,"pv_power"))
            summary=sums.get(slot)
            if pv is None or len(powers)!=len(ns):
                if summary is not None and (pv is not None or powers):
                    summary["incomplete"]+=1
                continue
            total=sum(powers)
            if summary is not None:summary["complete"]+=1
            if max(pv,total)>=_MPPT_FLOOR_KW:
                threshold=check("pv_sum_residual","consistency",i,slot,"pv_power",stamp,pv-total,max(pv,total))
                if summary is not None:
                    summary["screened"]+=1
                    summary["over_threshold"]+=abs(pv-total)>threshold
        if not aligned:
            a,b=(f.get((slot,"pv_power")) for slot in (1,2))
            if context is None and None not in (a,b) and max(a,b)>=Decimal("1"):
                check("pv_pair_difference","observation",i,1,"pv_power",stamp,a-b,max(a,b))
            a,b=(f.get((slot,"battery_soc")) for slot in (1,2))
            if None not in (a,b):
                check("soc_pair_difference","consistency",i,2,"battery_soc",stamp,b-a,max(a,b))
    alignment={}
    if aligned:
        from .temporal_alignment import paired_signal_frames
        sorted_frames=sorted(frames.items())
        for key in ("pv_power","battery_soc"):
            pairs=paired_signal_frames(sorted_frames,key)
            matched=0
            crossed=0
            for t,a,u,b in pairs:
                i=bisect_right(starts,t)-1
                j=bisect_right(starts,u)-1
                if i!=j or not 0<=i<len(buckets):
                    crossed+=1
                    continue
                matched+=1
                if key=="pv_power" and context is not None and context["configured"]:
                    normalized.append((a/context["kwp"][1],b/context["kwp"][2]))
                elif key=="pv_power" and context is None and max(a,b)>=Decimal("1"):
                    check("pv_pair_difference","observation",i,1,key,t,a-b,max(a,b))
                elif key=="battery_soc":
                    check("soc_pair_difference","consistency",i,2,key,u,b-a,max(a,b))
            alignment[key]={"matched_within_hour":matched,"crossed_hour_excluded":crossed,
                            "slot1_samples":sum((1,key) in f for _,f in sorted_frames),
                            "slot2_samples":sum((2,key) in f for _,f in sorted_frames)}
    ordered=sorted(events.values(),key=lambda e:(e["start"],e["category"],e["rule"],e["slot"] or 0,e["signal_key"] or ""))
    diagnostic={}
    if context is not None:
        closed=sum(b["end"]<=cutoff for b in buckets)
        ongoing=sum(b["start"]<cutoff<b["end"] for b in buckets)
        future=len(buckets)-closed-ongoing
        full=sum(b["end"]<=cutoff and computed["state"]=="full" for b,computed in zip(buckets,balance["buckets"]))
        diagnostic={"diagnostics_version":"context-v1","as_of_utc":cutoff,
            "calendar_hours":len(buckets),"completed_hours":closed,"ongoing_hours":ongoing,"future_hours":future,
            "completed_full_balance_hours":full,"completed_incomplete_balance_hours":closed-full,
            "telemetry":context["telemetry"],"telemetry_scope":"current_pv_sentinel_not_historical_coverage",
            "pv_context":{"configured":context["configured"],"orientation_state":context["orientation_state"],
                "planes":context["planes"],"installed_kwp":context["kwp"],
                "connected_mppt":[{"slot":slot,"mppt":n} for (slot,n),connected in sorted(context["trackers"].items()) if connected],
                "mppt_screen":{"scope":"archived_signal_exact_timestamp","rounding_model":"nearest_1W_0.1V_0.1A",
                    "floor_kw":_MPPT_FLOOR_KW,"trackers":[tracker_stats[k] for k in sorted(tracker_stats)],
                    "pv_sums":[sums[k] for k in sorted(sums)],"physical_verified":False},
                "raw_difference_screening":"not_applicable_geometry_and_capacity",
                "normalized_pairs":len(normalized),
                "mean_kw_per_kwp":{str(i+1):sum(v[i] for v in normalized)/len(normalized) for i in (0,1)} if normalized else {},
                "physical_fault_verified":False},
            "not_evaluated_reasons":{"pv_pair_difference":"Different capacity, orientation, resource and curtailment preclude a raw-power fault threshold",
                **({k:"Physical tracker configuration unavailable" for k in ("mppt_power_residual","pv_sum_residual")}
                   if not context["configured"] else {})}}
    return {"state":"available" if evaluated else "no_data","date":profile["date"],
            "events":ordered,"evaluated":evaluated,"sample_state":sample_state,"valid_frame_count":len(frames),
            "invalid_samples":invalid,"conflicting_samples":len(conflicts),"thresholds":ANOMALY_RULES,"physical_fault_verified":False,
            "expected_hours":len(buckets),"full_balance_hours":balance["summary"]["full_buckets"],
            "history_days":NIGHT_HISTORY_DAYS,"minimum_history_samples":NIGHT_MIN_HISTORY,
            **diagnostic,
            **({"sample_alignment":alignment,"comparison_method":"mutual_nearest_unique_2s_unweighted"} if aligned else {})}


def anomaly_counter_inputs(day,buckets,devices,today,legacy=False):
    """Share one counter read for the selected day and causal load baseline.

    Only the primary load counter spans historical hours. Other channels read
    the selected day; future dates keep the existing disjoint-window path.
    """
    primary=next((d for d in devices if d["slot_no"]==1),None)
    if legacy or primary is None or day.date()>today:
        return (build_energy_profile(day,"day",compare_shared=True,devices=devices,hourly=True),
                night_history_profile(day,buckets,primary,today))
    history=night_history_bounds(day,today)
    offset=len(history)
    windows=history+list(buckets)
    segments=[(primary["id"],["load_energy_total"],0),
              (primary["id"],[k for k in ENERGY_COUNTERS if k!="load_energy_total"],offset)]
    segments.extend((d["id"],list(ENERGY_COUNTERS),offset) for d in devices if d["id"]!=primary["id"])
    daily={};baseline={}
    for r in hourly_counter_segment_rows(segments,windows):
        i=int(r["bucket"])
        if i>=offset:
            daily[(r["device_id"],r["signal_key"],i-offset)]={**r,"bucket":i-offset}
        elif r["device_id"]==primary["id"] and r["signal_key"]=="load_energy_total":
            baseline[i]=r
    return (build_energy_profile(day,"day",compare_shared=True,devices=devices,hourly=True,preloaded=daily),
            night_history_profile(day,buckets,primary,today,preloaded=baseline))


@app.get("/api/v1/parallel/anomalies")
def parallel_anomalies():
    day,period=energy_profile_request()
    if period!="day":abort(400,description="Діагностика аномалій: оберіть добу")
    buckets=profile_bounds(day,"day")
    devices=timed_stage("inventory",parallel_registered_devices)
    today=datetime.now(ZoneInfo("Europe/Kyiv")).date()
    profile,history=timed_stage("counters_baseline",anomaly_counter_inputs,day,buckets,devices,today)
    samples=timed_stage("samples",anomaly_sample_rows,devices,buckets[0][0],buckets[-1][1])
    if len(samples)>INVERTER_ANALYTICS_LIMIT:samples=None
    context=None
    if request.args.get("diagnostics")=="context-v1":
        from .pv_profile import public_profile
        try:topology=public_profile().get("topology",{})
        except (OSError,ValueError,KeyError,TypeError):topology={}
        context=anomaly_diagnostic_context(topology,telemetry_observations(),datetime.now(timezone.utc).replace(tzinfo=None))
    report=timed_stage("report",anomaly_report,profile,devices,samples,history,aligned=request.args.get("alignment")=="bounded-v1" or context is not None,context=context)
    return timed_stage("encoding",lambda:jsonify(serialize(report)))


# Month heatmap: one metric per request, bounded SQL batches, real Kyiv hours.
HEATMAP_METRICS={"pv":((1,"pv_energy_total"),(2,"pv_energy_total")),
                 "pv1":((1,"pv_energy_total"),),"pv2":((2,"pv_energy_total"),),
                 "load":((1,"load_energy_total"),),"import":((1,"grid_import_total"),),
                 "export":((1,"grid_export_total"),),"charge":((1,"battery_charge_total"),),
                 "discharge":((1,"battery_discharge_total"),)}

def hourly_bounds(buckets):
    lo=buckets[0][0];hi=buckets[-1][1]
    if len(buckets)>745 or any(
            start!=lo+timedelta(hours=i) or end!=start+timedelta(hours=1)
            for i,(start,end,_,_) in enumerate(buckets)):
        raise ValueError("Expected contiguous hourly UTC windows within one month")
    return lo,hi


def hourly_counter_rows(device_id,keys,buckets):
    """Indexed hourly range for selected counters, with shared boundary samples.

    All supplied buckets must be contiguous one-hour UTC windows. Kyiv DST
    changes only their local labels, not their duration. Preserve the same
    closed-window reset, null and sample-gap semantics as profile_counter_rows.
    """
    if not buckets or not keys:return []
    keys=tuple(dict.fromkeys(keys))
    lo,hi=hourly_bounds(buckets)
    # Exact UTC hour boundary rows belong to both adjacent hours.
    # Partition by signal id as well as bucket to preserve per-counter resets.
    marks=",".join(["%s"]*len(keys))
    return rows(
        "WITH raw AS (SELECT s.id AS sid,s.signal_key,s.unit,"
        "m.observed_at_utc AS t,CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END AS v,"
        "TIMESTAMPDIFF(MICROSECOND,%s,m.observed_at_utc) AS us "
        "FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m "
        "ON m.device_id=%s AND m.signal_id=s.id "
        "AND m.observed_at_utc BETWEEN %s AND %s WHERE s.signal_key IN ("+marks+")), "
        "assigned AS (SELECT (us DIV 3600000000)-c.previous_hour AS bucket,"
        "sid,signal_key,unit,t,v FROM raw CROSS JOIN "
        "(SELECT 0 AS previous_hour UNION ALL SELECT 1) c "
        "WHERE (c.previous_hour=0 AND us<%s) OR "
        "(c.previous_hour=1 AND us>0 AND MOD(us,3600000000)=0)), "
        "ordered AS (SELECT bucket,signal_key,unit,t,v,"
        "LAG(v) OVER (PARTITION BY bucket,sid ORDER BY t) AS prev,"
        "LAG(t) OVER (PARTITION BY bucket,sid ORDER BY t) AS prev_at FROM assigned) "
        "SELECT bucket,signal_key,unit,COUNT(*) AS n,COUNT(v) AS valid_n,"
        "MIN(t) AS first_at,MAX(t) AS last_at,MIN(v) AS opening,MAX(v) AS closing,"
        "SUM(CASE WHEN prev>v THEN 1 ELSE 0 END) AS decreases,"
        "MAX(TIMESTAMPDIFF(MICROSECOND,prev_at,t)) AS max_gap_us "
        "FROM ordered GROUP BY bucket,signal_key,unit",
        (lo,device_id,lo,hi,*keys,len(buckets)*3600000000))


def hourly_counter_batch_rows(requests,buckets):
    """One round-trip for up to two device-specific indexed counter ranges."""
    if not buckets:return []
    if len(requests)>2 or len({device_id for device_id,_ in requests})!=len(requests):
        raise ValueError("Expected at most two distinct registered devices")
    queries=[]
    params=[]
    lo,hi=hourly_bounds(buckets)
    for device_id,keys in requests:
        keys=tuple(dict.fromkeys(keys))
        if not keys:continue
        marks=",".join(["%s"]*len(keys))
        queries.append("SELECT m.device_id,s.id AS sid,s.signal_key,s.unit,m.observed_at_utc AS t,CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END AS v,"
            "TIMESTAMPDIFF(MICROSECOND,%s,m.observed_at_utc) AS us "
            "FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m ON m.device_id=%s AND m.signal_id=s.id "
            "AND m.observed_at_utc BETWEEN %s AND %s WHERE s.signal_key IN ("+marks+")")
        params.extend((lo,device_id,lo,hi,*keys))
    if not queries:return []
    return rows("WITH raw AS ("+" UNION ALL ".join(queries)+"), "
        "assigned AS (SELECT (us DIV 3600000000)-c.previous_hour AS bucket,device_id,sid,signal_key,unit,t,v "
        "FROM raw CROSS JOIN (SELECT 0 AS previous_hour UNION ALL SELECT 1) c "
        "WHERE (c.previous_hour=0 AND us<%s) OR "
        "(c.previous_hour=1 AND us>0 AND MOD(us,3600000000)=0)), "
        "ordered AS (SELECT bucket,device_id,signal_key,unit,t,v,"
        "LAG(v) OVER (PARTITION BY bucket,device_id,sid ORDER BY t) AS prev,"
        "LAG(t) OVER (PARTITION BY bucket,device_id,sid ORDER BY t) AS prev_at FROM assigned) "
        "SELECT device_id,bucket,signal_key,unit,COUNT(*) AS n,COUNT(v) AS valid_n,MIN(t) AS first_at,MAX(t) AS last_at,"
        "MIN(v) AS opening,MAX(v) AS closing,SUM(CASE WHEN prev>v THEN 1 ELSE 0 END) AS decreases,"
        "MAX(TIMESTAMPDIFF(MICROSECOND,prev_at,t)) AS max_gap_us FROM ordered GROUP BY device_id,bucket,signal_key,unit",
        tuple(params)+(len(buckets)*3600000000,))


def heatmap_range_rows(requests,buckets):
    """Compute predecessor once per device/signal; assign shared boundaries later.

    A predecessor outside the assigned closed window must never contribute a
    reset or sample gap. Integer microseconds preserve boundary precision.
    """
    if not buckets:return []
    if len(requests)>2 or len({d for d,_ in requests})!=len(requests):raise ValueError("Expected distinct registered devices")
    return hourly_counter_segment_rows([(d,keys,0) for d,keys in requests],buckets)


def hourly_counter_segment_rows(segments,buckets):
    """Bounded indexed ranges on a shared UTC hour axis, disjoint signal sets."""
    if not buckets:return []
    if len(segments)>3 or len({d for d,_,_ in segments})>2:raise ValueError("Too many counter ranges")
    lo,hi=hourly_bounds(buckets)
    queries=[];params=[];seen=set()
    for device_id,keys,index in segments:
        if not isinstance(index,int) or not 0<=index<len(buckets):raise ValueError("Invalid counter range")
        keys=tuple(dict.fromkeys(keys))
        pairs={(device_id,k) for k in keys}
        if pairs & seen:raise ValueError("Overlapping counter ranges")
        seen.update(pairs)
        if not keys:continue
        marks=",".join(["%s"]*len(keys))
        queries.append("SELECT m.device_id,s.id AS sid,s.signal_key,s.unit,m.observed_at_utc AS t,CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END AS v,"
                       "TIMESTAMPDIFF(MICROSECOND,%s,m.observed_at_utc) AS us "
                       "FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m ON m.device_id=%s AND m.signal_id=s.id "
                       "AND m.observed_at_utc BETWEEN %s AND %s WHERE s.signal_key IN ("+marks+")")
        params.extend((lo,device_id,buckets[index][0],hi,*keys))
    if not queries:return []
    return rows("WITH raw AS ("+" UNION ALL ".join(queries)+"), "
                "ordered AS (SELECT raw.*,LAG(v) OVER (PARTITION BY device_id,sid ORDER BY t) AS prev,"
                "LAG(us) OVER (PARTITION BY device_id,sid ORDER BY t) AS prev_us FROM raw), "
                "assigned AS (SELECT (us DIV 3600000000)-c.previous_hour AS bucket,ordered.* "
                "FROM ordered CROSS JOIN (SELECT 0 AS previous_hour UNION ALL SELECT 1) c "
                "WHERE (c.previous_hour=0 AND us<%s) OR "
                "(c.previous_hour=1 AND us>0 AND MOD(us,3600000000)=0)) "
                "SELECT device_id,bucket,signal_key,unit,COUNT(*) AS n,COUNT(v) AS valid_n,MIN(t) AS first_at,"
                "MAX(t) AS last_at,MIN(v) AS opening,MAX(v) AS closing,"
                "SUM(CASE WHEN prev_us>=bucket*3600000000 AND prev>v THEN 1 ELSE 0 END) AS decreases,"
                "MAX(CASE WHEN prev_us>=bucket*3600000000 THEN us-prev_us END) AS max_gap_us "
                "FROM assigned GROUP BY device_id,bucket,signal_key,unit",tuple(params)+(len(buckets)*3600000000,))


def heatmap_counter_rows(device_id,key,buckets):
    return hourly_counter_rows(device_id,[key],buckets)


@lru_cache(maxsize=24)
def heatmap_month_bounds(month):
    # Cache immutable calendar geometry only, never mutable archive values.
    opening=datetime.strptime(month,"%Y-%m")
    end=(opening+timedelta(days=32)).replace(day=1)
    zone=ZoneInfo("Europe/Kyiv")
    start=opening.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
    stop=end.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
    return tuple((start+timedelta(hours=i),start+timedelta(hours=i+1),"","")
                 for i in range(int((stop-start).total_seconds()//3600)))


@lru_cache(maxsize=24)
def heatmap_calendar_labels(buckets):
    """Immutable local-calendar labels only; never cache measurement data."""
    zone=ZoneInfo("Europe/Kyiv")
    return tuple((local.date().isoformat(),local.hour,local.fold,local.strftime("%z"))
                 for lo,_,_,_ in buckets
                 for local in (lo.replace(tzinfo=timezone.utc).astimezone(zone),))


def exact_heatmap_json(report):
    """Encode directly with the same scalar contract as serialize + jsonify."""
    def default(value):
        if isinstance(value,(datetime,Decimal)):return serialize(value)
        raise TypeError("Unexpected heatmap JSON value")
    # Match Flask's JSON provider's sorting, ASCII and compactness policy.
    compact=app.json.compact
    options={"separators":(",",":")} if compact is True or (compact is None and not app.debug) else {"indent":2}
    return app.response_class(app.json.dumps(report,default=default,**options)+"\n",mimetype=app.json.mimetype)


def compact_heatmap_reading(r):
    row=[r["status"],r["value"]]
    if "samples" in r:row.extend([r["first_at"],r["last_at"],r["samples"],r["max_gap_seconds"]])
    return row


def energy_heatmap_report(buckets,metric,devices,found,compact=False,legacy=False):
    labels=heatmap_calendar_labels(tuple(buckets))
    slots={int(d["slot_no"]):d for d in devices}
    members=HEATMAP_METRICS[metric]
    sources=[{"slot":slot,"device":slots[slot]["device_key"] if slot in slots else None,"key":key} for slot,key in members]
    cells=[]
    full=partial=0
    total=Decimal(0)
    maximum=None
    for i,(lo,hi,label,local_key) in enumerate(buckets):
        day,hour,fold,offset=labels[i]
        raw=[found.get((slot,key,i)) for slot,key in members]
        # An empty interval cannot contain a valid counter, reset, or partial
        # coverage. Skip repeated conversion and window validation only here.
        if not legacy and not any(raw):
            if compact:
                cells.append([day,hour,fold,offset,"missing",None,[["missing",None] for _ in members]])
            else:
                cells.append({"start":lo,"end":hi,"day":day,"hour":hour,"fold":fold,
                              "offset":offset,"state":"missing","value":None,
                              "readings":[{**source,"value":None,"status":"missing"} for source in sources]})
            continue
        readings=[profile_reading(row,lo,hi) for row in raw]
        windows=[counter_window(r) for r in readings]
        value=None
        if any(w is None for w in windows):
            state="reset" if any(r["status"]=="reset" for r in readings) else "invalid" if any(r["status"]=="invalid" for r in readings) else "missing"
        elif len({w[:2] for w in windows})!=1 or not lo<=windows[0][0]<windows[0][1]<=hi:
            state="unaligned"
        else:
            value=sum(w[2] for w in windows)
            state="full" if windows[0][:2]==(lo,hi) else "partial"
            if state=="full":
                full+=1;total+=value
                maximum=value if maximum is None else max(maximum,value)
            else:partial+=1
        if compact:
            cells.append([day,hour,fold,offset,state,value,
                          [compact_heatmap_reading(r) for r in readings]])
        else:
            cells.append({"start":lo,"end":hi,"day":day,"hour":hour,"fold":fold,
                          "offset":offset,"state":state,"value":value,
                          "readings":[{**source,**reading} for source,reading in zip(sources,readings)]})
    report={"metric":metric,"unit":"kWh","cells":cells,"summary":{"expected_hours":len(cells),"full_hours":full,
                "partial_hours":partial,"excluded_hours":len(cells)-full-partial,
                "full_total_kwh":total if full else None,"full_max_kwh":maximum},
            "aggregation_verified":False,"method":"exact_counter_windows_no_extrapolation"}
    if compact:report.update(format="compact-v1",start=buckets[0][0] if cells else None,members=sources if cells else [])
    return report


def compact_heatmap_report(report):
    """Versioned lossless wire format. Legacy object representation remains default."""
    cells=report["cells"]
    members=[{k:r[k] for k in ("slot","device","key")} for r in cells[0]["readings"]] if cells else []
    packed=[]
    for c in cells:
        readings=[]
        for r in c["readings"]:
            row=[r["status"],r["value"]]
            if "samples" in r:
                row.extend([r["first_at"],r["last_at"],r["samples"],r["max_gap_seconds"]])
            readings.append(row)
        packed.append([c["day"],c["hour"],c["fold"],c["offset"],c["state"],c["value"],readings])
    return {**{k:v for k,v in report.items() if k!="cells"},
            "format":"compact-v1","start":cells[0]["start"] if cells else None,
            "members":members,"cells":packed}


@app.get("/api/v1/energy/heatmap")
def energy_heatmap():
    month=request.args.get("month","")
    metric=request.args.get("metric","pv")
    wire_format=request.args.get("format","full")
    if wire_format not in {"full","compact-v1"}:
        abort(400,description="Некоректний формат теплової карти")
    try:
        if not re.fullmatch(r"\d{4}-\d{2}",month) or metric not in HEATMAP_METRICS:raise ValueError("parameters")
        opening=datetime.strptime(month,"%Y-%m")
        if not 2000<=opening.year<=2100:raise ValueError("year")
    except ValueError:
        abort(400,description="Некоректний місяць або показник")
    buckets=heatmap_month_bounds(month)
    devices=timed_stage("inventory",parallel_registered_devices)
    method=request.args.get("method")
    if method in ("bounded-v1","branch-bounded-v1"):
        if wire_format!="full":abort(400,description="Оцінки меж: використовуйте повний формат")
        from . import counter_estimates as ce
        branch=method=="branch-bounded-v1"
        members=ce.branch_heatmap_members(metric) if branch else HEATMAP_METRICS[metric]
        try:
            cutoff,result,errors=ce.load_estimates(open_db,None,devices,members,buckets)
            report=ce.heatmap(devices,buckets,cutoff,result,errors,metric,members)
            if branch:
                report.update(counter_scope="branch_gross_sum" if len(members)==2 else "single_branch",
                              physical_scope_verified=False,source_slots=[slot for slot,_ in members])
            return jsonify(serialize({"month":month,**report}))
        except (TimeoutError,pymysql.MySQLError):
            LOGGER.warning("Bounded counter heatmap unavailable")
            return jsonify({"state":"unavailable","method":ce.METHOD,"reason":"archive_read_or_budget_unavailable",
                            "cells":[],"aggregation_verified":False})
    slots={int(d["slot_no"]):d for d in devices}
    found={}
    selected=[(slot,key,slots[slot]["id"]) for slot,key in HEATMAP_METRICS[metric] if slot in slots]
    by_id={device_id:slot for slot,_,device_id in selected}
    for r in timed_stage("counters",heatmap_range_rows,[(device_id,[key]) for _,key,device_id in selected],buckets):
        found[(by_id[r["device_id"]],r["signal_key"],int(r["bucket"]))]=r
    report={"month":month,**timed_stage("report",energy_heatmap_report,buckets,metric,devices,found,compact=wire_format=="compact-v1")}
    return timed_stage("encoding",exact_heatmap_json,report)


@app.get("/api/v1/energy/hourly")
def hourly_balance():
    try:
        day = datetime.strptime(request.args.get("day", ""), "%Y-%m-%d")
    except ValueError:
        abort(400, description="Оберіть добу")
    if not 2000 <= day.year <= 2100:
        abort(400, description="Дата поза діапазоном")
    zone = ZoneInfo("Europe/Kyiv")
    hour = timedelta(hours=1)
    def midnight(d):
        return d.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
    start, end = midnight(day), midnight(day+timedelta(days=1))
    prior = midnight(day-timedelta(days=1))
    compare = request.args.get("compare") == "1"
    if request.args.get("method")=="branch-calendar-v1":
        from .counter_calendar import hourly_branch_report
        try:
            # The existing daily report contains exactly the hourly branch
            # ledger consumed here. Use only the already validated, bounded
            # cache, never a partially materialized or mixed-source comparison.
            cached=prior_cached=None
            if not app.testing and request.args.get("fresh")!="1":
                from .daily_report_cache import configured_path
                path=configured_path()
                if path is not None and path.is_file():
                    registered=parallel_registered_devices()
                    cached=materialized_daily_report("energy",day,registered)
                    if compare and cached is not None:
                        prior_cached=materialized_daily_report("energy",day-timedelta(days=1),registered)
            if cached is not None and (not compare or prior_cached is not None):
                try:
                    from .counter_calendar import hourly_cached_branch_report
                    return jsonify(serialize(hourly_cached_branch_report(cached,prior_cached)))
                except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
                    LOGGER.warning("Cached hourly balance rejected; reading archive")
            if g.get("read_cache_state")=="materialized_daily_report":
                g.pop("read_cache_state",None)
            report=bounded_counter_profile(day,"day",compare=True,calendar=True,branch_sum=True)
            previous=bounded_counter_profile(day-timedelta(days=1),"day",compare=True,calendar=True,branch_sum=True) if compare else None
            return jsonify(serialize(hourly_branch_report(report,previous)))
        except (TimeoutError,pymysql.MySQLError):
            LOGGER.warning("Branch hourly balance unavailable")
            return jsonify({"state":"unavailable","hours":[],"aggregation_verified":False})
    devices = parallel_registered_devices()
    channels = {"pv1":None,"pv2":None}
    for d in devices:
        channels["pv"+str(d["slot_no"])] = (d,"pv_energy_total")
    for k in ENERGY_COUNTERS[1:]:
        channels[k] = (devices[0], k) if devices else None
    first = prior if compare else start
    by_hour = {}
    for device in devices:
        keys = [source[1] for source in channels.values() if source and source[0]["id"]==device["id"]]
        marks = ",".join(["%s"]*len(keys))
        samples = rows("SELECT s.signal_key,s.unit,m.observed_at_utc AS t,CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END AS v "
                       "FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
                       "WHERE m.device_id=%s AND s.signal_key IN ("+marks+") "
                       "AND m.observed_at_utc BETWEEN %s AND %s ORDER BY m.observed_at_utc",
                       (device["id"],)+tuple(keys)+(first,end))
        for r in samples:
            t = r["t"]
            h = t.replace(minute=0,second=0,microsecond=0)
            channel = "pv"+str(device["slot_no"]) if r["signal_key"]=="pv_energy_total" else r["signal_key"]
            value = None
            if r["unit"] in {"кВт·год","кВт⋅год","кВт*год","kWh","кВт·г"} and r["v"] is not None:
                try:
                    candidate = Decimal(str(r["v"]))
                    if candidate.is_finite() and candidate >= 0:
                        value = candidate
                except (ValueError, ArithmeticError):
                    pass
            for bucket in ([h-hour,h] if t==h else [h]):
                by_hour.setdefault((bucket,channel),{})[t-bucket] = value

    def delta(samples, lo=None, hi=None):
        items = [(t,v) for t,v in samples.items() if lo is None or lo<=t<=hi]
        result = {"value":None,"status":"missing"}
        if not items:
            return result
        a,opening = items[0]
        b,closing = items[-1]
        result.update(opening=opening,closing=closing)
        if any(v is None for t,v in items):
            result["status"]="invalid"
        elif any(y[1]<x[1] for x,y in zip(items,items[1:])):
            result["status"]="reset"
        elif b>a:
            result.update(value=closing-opening,status="full" if a==timedelta() and b==hour else "partial")
        return result

    # Match Kyiv wall-clock hours, including the fold on the autumn transition.
    def key(h):
        local = h.replace(tzinfo=timezone.utc).astimezone(zone)
        return local.hour,local.fold
    prior_hours = {}
    h = prior
    while h<start:
        prior_hours[key(h)] = h
        h += hour
    output = []
    h = start
    while h<end:
        local = h.replace(tzinfo=timezone.utc).astimezone(zone)
        bucket = {"start":h,"end":h+hour,"label":local.strftime("%H:%M"),"offset":local.strftime("%z"),
                  "channels":{},"comparison":{}}
        previous = prior_hours.get(key(h))
        for channel in channels:
            samples = by_hour.get((h,channel),{})
            reading = delta(samples)
            if samples:
                reading.update(first_at=h+min(samples),last_at=h+max(samples))
            bucket["channels"][channel] = reading
        if compare and previous is not None:
            for name,members in [("pv",["pv1","pv2"])]+[(c,[c]) for c in ENERGY_COUNTERS[1:]]:
                sets = [by_hour.get((base,c),{}) for base in (h,previous) for c in members]
                common = set.intersection(*(set(s) for s in sets))
                if len(common)<2:
                    continue
                lo,hi = min(common),max(common)
                vals = [delta(s,lo,hi)["value"] for s in sets]
                if None not in vals:
                    n=len(members)
                    bucket["comparison"][name]={"current":sum(vals[:n]),"previous":sum(vals[n:]),
                        "seconds":(hi-lo).total_seconds(),"first_at":h+lo,"last_at":h+hi,
                        "prior_first":previous+lo,"prior_last":previous+hi}
        output.append(bucket)
        h += hour
    sources = {c:{"device":d[0]["device_key"],"key":d[1]} for c,d in channels.items() if d}
    return jsonify(serialize({"hours":output,"sources":sources,"prior_day":(day-timedelta(days=1)).date().isoformat()}))


def energy_period(anchor, period):
    local = anchor.replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Europe/Kyiv"))
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "month":
        start = start.replace(day=1)
    elif period == "year":
        start = start.replace(month=1, day=1)
    return start.astimezone(timezone.utc).replace(tzinfo=None)


def daily_pv_readings(device_id, start, anchor, *, details=False, now=None):
    """One bounded SQL statement instead of one request per Kyiv calendar day.

    Keep the latest non-NULL actual reading, including zero. The lower and
    upper limits are exact UTC instants, preserving partial days and DST.
    """
    zone = ZoneInfo("Europe/Kyiv")
    local = start.replace(tzinfo=timezone.utc).astimezone(zone).replace(
        hour=0, minute=0, second=0, microsecond=0)
    bounds = []
    calendar_bounds={}
    while local.astimezone(timezone.utc).replace(tzinfo=None) <= anchor:
        following = local + timedelta(days=1)
        lower = max(start, local.astimezone(timezone.utc).replace(tzinfo=None))
        upper = following.astimezone(timezone.utc).replace(tzinfo=None)
        day=local.date().isoformat()
        bounds.append((day, lower, upper))
        calendar_bounds[day]=(local.astimezone(timezone.utc).replace(tzinfo=None),upper)
        local = following
    if not bounds:
        return []
    # Independent, literal-bound lookups in one round trip. Do not use an
    # outer calendar CTE correlated into ORDER BY/LIMIT: on the live MySQL
    # 8.0.45 plan that returned the same out-of-range row for both days.
    # Each scalar subquery has its own device, signal and temporal predicates.
    if details and now is None:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
    cutoff = min(anchor, now) if details else anchor
    statements = []
    params = []
    for day, lower, upper in bounds:
        if lower > cutoff:
            continue
        statements.append(
            "SELECT %s AS day,(SELECT JSON_OBJECT('value',CAST(m.value_decimal AS CHAR),"
            "'observed_at',CAST(m.observed_at_utc AS CHAR)) FROM rakurs_signals s "
            "STRAIGHT_JOIN rakurs_samples m FORCE INDEX (PRIMARY) "
            "ON m.device_id=%s AND m.signal_id=s.id "
            "WHERE s.signal_key='pv_energy_today' AND m.quality='good' AND m.value_decimal>=0 "
            + ("AND s.unit IN ('кВт·год','кВт⋅год','кВт*год','kWh','кВт·г') " if details else "") +
            "AND m.observed_at_utc>=CAST(%s AS DATETIME(6)) "
            "AND m.observed_at_utc<CAST(%s AS DATETIME(6)) "
            "AND m.observed_at_utc<=CAST(%s AS DATETIME(6)) "
            "ORDER BY m.observed_at_utc DESC LIMIT 1) AS reading")
        params.extend((day, device_id, lower, upper, cutoff))
    result = rows(" UNION ALL ".join(statements), tuple(params)) if statements else []
    by_day = {item["day"]: item["reading"] for item in result}
    if len(by_day) != len(result) or not set(by_day) <= {d for d, _, _ in bounds}:
        raise ValueError("Invalid daily PV calendar")
    out = []
    for day, lower, upper in bounds:
        raw = by_day.get(day)
        value = stamp = None
        if raw is not None:
            reading = json.loads(raw) if isinstance(raw, str) else raw
            value = Decimal(str(reading["value"]))
            stamp = datetime.fromisoformat(reading["observed_at"])
            if not value.is_finite() or value < 0 or not lower <= stamp < upper or stamp > cutoff:
                raise ValueError("Invalid daily PV reading")
        if not details:
            if value is not None:
                out.append(dict(day=day, value=value))
            continue
        day_start, day_end = calendar_bounds[day]
        state = ("future" if lower > now else "ongoing" if day_end > now else
                 "partial" if lower > day_start or anchor < day_end-timedelta(microseconds=1) else "elapsed")
        if state == "elapsed" and value is None:
            state = "missing"
        out.append(dict(day=day, value=value, observed_at_utc=stamp, state=state,
                        start=lower, end=min(anchor,upper), calendar_start=day_start, calendar_end=day_end,
                        coverage_verified=False, source="daily_counter_last_report"))
    return out


@app.get("/api/v1/energy")
def energy():
    """Read-only observed counter differences; never sum shared device reports."""
    period = request.args.get("period", "day")
    if period not in {"day", "month", "year", "all", "range"}:
        abort(400, description="Некоректний період енергії")
    # Explicit calendar selection follows the same Kyiv period as site V2.
    # Undated clients retain their latest-device anchor.
    meta = {"period": period}
    if "date" in request.args:
        from .site_rollup import site_period_dates
        from .energy_period_rollup import utc_midnight
        if len(request.args.getlist("date")) != 1 or "start" in request.args or "end" in request.args:
            abort(400, description="Неоднозначні межі календарного звіту")
        day, _ = energy_profile_request()
        first, following = site_period_dates(day.date(), period)
        start, exclusive = utc_midnight(first), utc_midnight(following)
        meta.update(date=day.date().isoformat(), start=start, period_end=exclusive)
    empty = {**meta, "counters": [], "anchor": None, "aggregate_verified": False}
    device_id = selected_overview_device_id()
    if device_id is None:
        return jsonify(serialize(empty))
    if period == "range":
        start, anchor = checked_utc("start"), checked_utc("end")
        if not 0 < (anchor-start).total_seconds() <= 31*86400:
            abort(400, description="Некоректний часовий інтервал")
        # The explicit range already supplies the anchor. Keep the former
        # empty-device contract using an indexed existence read, not MAX
        # over millions of observations whose result would be discarded.
        if not one("SELECT 1 AS present FROM rakurs_samples FORCE INDEX (PRIMARY) "
                   "WHERE device_id=%s LIMIT 1", (device_id,)):
            return jsonify(serialize(empty))
    else:
        latest_row = one("SELECT MAX(observed_at_utc) AS stamp FROM rakurs_samples "
                         "WHERE device_id=%s", (device_id,))
        anchor = latest_row.get("stamp") if latest_row else None
        if not isinstance(anchor, datetime):
            return jsonify(serialize(empty))
        if anchor.tzinfo is not None:
            anchor = anchor.astimezone(timezone.utc).replace(tzinfo=None)
        if "date" in meta:
            # SQL BETWEEN is inclusive at DATETIME(6) resolution.
            anchor = min(anchor, exclusive-timedelta(microseconds=1))
            if anchor < start:
                return jsonify(serialize(empty))
        elif period == "all":
            opening = one("SELECT MIN(observed_at_utc) AS stamp FROM rakurs_samples WHERE device_id=%s",(device_id,))
            start = (opening or {}).get("stamp") or anchor
        else:
            start = energy_period(anchor, period)
    placeholders = ",".join("%s" for _ in ENERGY_COUNTERS)
    # MySQL 8 window functions: inspect all stored numeric counter samples
    # within the requested period, including any decreases/resets.
    data = rows(
        "WITH ordered AS ("
        "SELECT s.signal_key,s.unit,m.observed_at_utc,CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END AS value_decimal,"
        "LAG(CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END) OVER (PARTITION BY s.id ORDER BY m.observed_at_utc) AS prev,"
        "FIRST_VALUE(CASE WHEN m.quality='good' AND m.value_decimal>=0 THEN m.value_decimal ELSE NULL END) OVER (PARTITION BY s.id ORDER BY m.observed_at_utc) AS opening_value,"
        "ROW_NUMBER() OVER (PARTITION BY s.id ORDER BY m.observed_at_utc DESC) AS last_rank "
        "FROM rakurs_signals s JOIN rakurs_samples m ON m.signal_id=s.id "
        "WHERE m.device_id=%s AND s.signal_key IN (" + placeholders + ") "
        "AND m.observed_at_utc BETWEEN %s AND %s) "
        "SELECT signal_key,unit,COUNT(*) AS samples,COUNT(value_decimal) AS valid_samples,MIN(observed_at_utc) AS first_at,"
        "MAX(observed_at_utc) AS last_at,MAX(CASE WHEN last_rank=1 THEN value_decimal END) AS closing_value,"
        "MAX(opening_value) AS opening_value,SUM(CASE WHEN prev>value_decimal THEN 1 ELSE 0 END) AS decreases "
        "FROM ordered GROUP BY signal_key,unit",
        (device_id,) + ENERGY_COUNTERS + (start, anchor))
    result = []
    for item in data:
        first, last = item["opening_value"], item["closing_value"]
        valid = (item["samples"] >= 2 and item["valid_samples"] == item["samples"] and not item["decreases"] and
                 first is not None and last is not None and last >= first and
                 item["unit"] in {"кВт·год", "кВт⋅год", "кВт*год", "kWh", "кВт·г"})
        result.append({"key": item["signal_key"], "unit": item["unit"],
                       "value": last-first if valid else None,
                       "samples": item["samples"], "first_at": item["first_at"],
                       "last_at": item["last_at"], "decreases": item["decreases"],
                       "coverage_seconds": max(0,(item["last_at"]-item["first_at"]).total_seconds()),
                       "requested_seconds": max(0,(anchor-start).total_seconds())})
    detail=request.args.get("daily_details")=="1" and period=="range"
    daily = daily_pv_readings(device_id,start,anchor,details=True) if detail else daily_pv_readings(device_id,start,anchor) if period=="range" else []
    return jsonify(serialize({**meta, "anchor": anchor, "start": start,
                              "daily": [{"day":r["day"],"value":r["value"]} for r in daily if r["value"] is not None] if detail else daily,
                              **({"daily_details":daily} if detail else {}), "counters": result, "aggregate_verified": False}))


@app.get("/api/v1/solar/calendar")
def solar_calendar():
    month = request.args.get("month", "")
    if not re.fullmatch(r"(?:19|20)\d{2}-(?:0[1-9]|1[0-2])", month):
        abort(400, description="Некоректний місяць")
    zone = ZoneInfo("Europe/Kyiv")
    opening = datetime.strptime(month, "%Y-%m").replace(tzinfo=zone)
    following = (opening + timedelta(days=32)).replace(day=1)
    devices = parallel_registered_devices()
    ids = tuple(d["id"] for d in devices)
    days = {}
    now=datetime.now(timezone.utc).replace(tzinfo=None)
    if ids:
        # UTC hour buckets remain distinct during the autumn clock change.
        utc_bounds = tuple(d.astimezone(timezone.utc).replace(tzinfo=None) for d in (opening, following))
        hourly = rows(
            "WITH ranked AS (SELECT m.device_id,m.observed_at_utc,m.value_decimal,"
            "ROW_NUMBER() OVER (PARTITION BY m.device_id,DATE(m.observed_at_utc),"
            "HOUR(m.observed_at_utc) ORDER BY m.observed_at_utc DESC) AS ordinal "
            "FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
            "WHERE s.signal_key='pv_energy_today' AND m.quality='good' AND m.value_decimal>=0 "
            "AND m.observed_at_utc >= %s AND m.observed_at_utc < %s AND m.observed_at_utc <= %s AND m.device_id IN ("
            + ",".join(["%s"]*len(ids)) + ")) SELECT device_id,observed_at_utc,value_decimal "
            "FROM ranked WHERE ordinal=1 ORDER BY observed_at_utc", utc_bounds + (now,) + ids)
        slots = {d["id"]:str(d["slot_no"]) for d in devices}
        for row in hourly:
            local_day = row["observed_at_utc"].replace(tzinfo=timezone.utc).astimezone(zone).date().isoformat()
            item = days.setdefault(local_day, {}).setdefault(slots[row["device_id"]], {"hours":0})
            item["hours"] += 1
            item["kwh"] = row["value_decimal"]
            item["last_at_utc"] = row["observed_at_utc"]
    # Historical specific yield depends on confirmed physical DC capacity,
    # not on permission to send coordinates to an external weather provider.
    from .pv_profile import load as load_profile
    try:
        profile = load_profile()
    except (OSError, ValueError, TypeError, KeyError):
        profile = None
    kwp = {str(a["slot"]):a["kwp"] for a in (profile or {}).get("arrays", [])
           if "kwp" in a["confirmed"] and a["kwp"] is not None}
    from .pv_profile import load_topology,topology_summary
    try:
        topology=load_topology()
        if topology is not None:
            kwp={str(i["slot"]):i["kwp"] for i in topology_summary(topology)["inverters"] if i["kwp"]>0}
    except (OSError,ValueError,TypeError,KeyError):
        kwp={}
    coverage={}
    for i in range((following.date()-opening.date()).days):
        local=opening+timedelta(days=i)
        lo=local.astimezone(timezone.utc).replace(tzinfo=None)
        hi=(local+timedelta(days=1)).astimezone(timezone.utc).replace(tzinfo=None)
        key=local.date().isoformat()
        expected=int((hi-lo).total_seconds()/3600)
        elapsed=max(0,min(expected,int((now-lo).total_seconds()//3600)))
        row=days.get(key,{})
        # A present partial UTC hour is not a completed hour.
        slots={}
        for slot in ("1","2"):
            r=row.get(slot,{})
            last=r.get("last_at_utc")
            active=last is not None and last.replace(minute=0,second=0,microsecond=0)+timedelta(hours=1)>now
            count=max(0,r.get("hours",0)-int(active))
            slots[slot]={"recorded_completed_hours":count,"missing_completed_hours":max(0,elapsed-count)}
        state="future" if lo>now else "ongoing" if now<hi else "complete" if all(x["recorded_completed_hours"]==expected for x in slots.values()) else "missing" if not row else "partial"
        coverage[key]={"state":state,"calendar_hours":expected,"completed_hours":elapsed,"slots":slots}
    return jsonify(serialize({"days":days,"kwp":kwp,"coverage":coverage,"as_of_utc":now,
        "method":"latest_daily_counter_observation_v1","physical_energy_verified":False}))


@app.get("/api/v1/weather/status")
def weather_source_status():
    from .weather_status import report
    from .pv_forecast import forecast_readiness,peek_forecast,load_config as load_pv_config
    result=report()
    result["pv_forecast_readiness"]=forecast_readiness()
    forecast=peek_forecast()
    try:
        config=load_pv_config()
        provider=config.get("provider") if config else None
    except (OSError,ValueError,TypeError,KeyError):
        provider=None
    # Never return configuration, credentials or raw payloads.
    result["pv_forecast"]={k:forecast.get(k) for k in ("state","provider","common_hours","complete","updated_at_utc","model_cycle_utc","cache_age_seconds","refresh_error")}
    result["pv_forecast"]["configured_provider"]=provider
    result["pv_forecast"]["provider_requests"]=False
    return jsonify(result)


@app.get("/api/v1/weather/history")
def weather_history():
    import sqlite3
    from .weather_history import report
    period=request.args.get("period","day")
    raw=request.args.get("date","")
    try:
        if period not in {"day","month","year"} or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",raw):
            raise ValueError("Invalid period or date")
        day=datetime.strptime(raw,"%Y-%m-%d").date()
        if not 2025<=day.year<=2100:
            raise ValueError("Invalid year")
    except ValueError:
        abort(400,description="Некоректна дата погодного архіву")
    try:
        return jsonify(report(day,period))
    except (OSError,ValueError,sqlite3.Error):
        return jsonify({"state":"unavailable","source":"NASA POWER","buckets":[]})


@app.get("/api/v1/weather/solar")
def solar_resource():
    import sqlite3
    from .solar_resource import report
    period=request.args.get("period","day")
    raw=request.args.get("date","")
    try:
        if period not in {"day","month","year"} or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",raw):
            raise ValueError("Invalid period or date")
        day=datetime.strptime(raw,"%Y-%m-%d").date()
        if not 2025<=day.year<=2100:
            raise ValueError("Invalid year")
    except ValueError:
        abort(400,description="Некоректна дата сонячного архіву")
    try:
        return jsonify(report(day,period))
    except (OSError,ValueError,sqlite3.Error):
        return jsonify({"state":"unavailable","buckets":[]})


@app.get("/api/v1/weather/pv-profile")
def pv_engineering_profile():
    from .pv_profile import public_profile
    return jsonify(public_profile())


@app.get("/api/v1/weather/poa")
def solar_poa():
    import sqlite3
    from .solar_resource import scenario_parameters,scenario_report
    period=request.args.get("period","day")
    raw=request.args.get("date","")
    try:
        if period not in {"day","month","year"} or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",raw):
            raise ValueError("Invalid period or date")
        day=datetime.strptime(raw,"%Y-%m-%d").date()
        if not 2025<=day.year<=2100:
            raise ValueError("Invalid year")
        from .pv_profile import arguments
        args=arguments(request.args)
        if args.get("basis")=="geometry_plane":
            from .solar_resource import optimization_parameters
            params=optimization_parameters(args)
        else:
            params=scenario_parameters(args)
    except (ValueError,TypeError,OverflowError):
        abort(400,description="Некоректні параметри сонячного сценарію")
    try:
        return jsonify(scenario_report(day,period,params))
    except (OSError,ValueError,sqlite3.Error,KeyError):
        return jsonify({"state":"unavailable","buckets":[]})


@app.get("/api/v1/weather/poa/optimize")
def solar_poa_optimize():
    import sqlite3
    from .solar_resource import optimization_parameters,optimization_report
    period=request.args.get("period","month")
    raw=request.args.get("date","")
    try:
        if period not in {"month","season","year"} or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",raw):
            raise ValueError("Invalid period or date")
        day=datetime.strptime(raw,"%Y-%m-%d").date()
        if not 2025<=day.year<=2100:
            raise ValueError("Invalid year")
        from .pv_profile import arguments
        params=optimization_parameters(arguments(request.args))
    except (ValueError,TypeError,OverflowError):
        abort(400,description="Некоректні параметри оптимізації нахилу")
    try:
        return jsonify(optimization_report(day,period,params))
    except (OSError,ValueError,sqlite3.Error,KeyError):
        return jsonify({"state":"unavailable","arrays":[]})


def pv_resource_comparison(buckets,devices,counters,potential,params,cutoff=None):
    """Compare only complete UTC-aligned calendar intervals, not estimated losses."""
    arrays={a["slot"]:a for a in params["arrays"]}
    slots={d["slot_no"]:d for d in devices}
    expected=sum(int((hi-lo).total_seconds()//3600) for lo,hi,_,_ in buckets)
    def accumulator():
        return {"hours":0,"intervals":0,"archive_kwh":0.,"poa_wh_m2":0.,"specific_kwh_kwp":0.,"scenario_kwh":0.}
    sums={s:accumulator() for s in (1,2)}
    common={s:accumulator() for s in (1,2)}
    counter_sums={s:{"hours":0,"energy":Decimal(0)} for s in (1,2)}
    counter_common={s:{"hours":0,"energy":Decimal(0)} for s in (1,2)}
    completed=sum(int((hi-lo).total_seconds()//3600) for lo,hi,_,_ in buckets if cutoff is None or hi<=cutoff)
    future=sum(int((hi-lo).total_seconds()//3600) for lo,hi,_,_ in buckets if cutoff is not None and lo>=cutoff)
    ongoing=expected-completed-future
    def finish(acc,slot):
        v=dict(acc)
        if not v["hours"]:
            for k in ("archive_kwh","poa_wh_m2","specific_kwh_kwp","scenario_kwh"):v[k]=None
        if arrays[slot]["kwp"] is None:v["scenario_kwh"]=None
        model=v["scenario_kwh"]
        v["archive_to_scenario_pct"]=round(100*v["archive_kwh"]/model,4) if model is not None and model>0 else None
        v["difference_kwh"]=round(v["archive_kwh"]-model,6) if model is not None else None
        kwp=arrays[slot]["kwp"]
        v["archive_specific_kwh_kwp"]=round(v["archive_kwh"]/kwp,6) if v["archive_kwh"] is not None and kwp is not None and kwp>0 else None
        v["scenario_deviation_pct"]=round(100*(v["archive_kwh"]-model)/model,4) if model is not None and model>0 else None
        v["coverage_pct"]=round(100*v["hours"]/expected,4) if expected else 0
        if cutoff is not None:v["completed_coverage_pct"]=round(100*v["hours"]/completed,4) if completed else None
        return v
    def accumulate(acc,v,hours):
        acc["hours"]+=hours;acc["intervals"]+=1
        for k in ("archive_kwh","poa_wh_m2","specific_kwh_kwp","scenario_kwh"):
            if v[k] is not None:acc[k]+=v[k]
    result=[]
    for i,(lo,hi,label,local_key) in enumerate(buckets):
        start=int(lo.replace(tzinfo=timezone.utc).timestamp())
        end=int(hi.replace(tzinfo=timezone.utc).timestamp())
        stamps=range(start,end,3600)
        hours=len(stamps)
        by_slot=[]
        observed={}
        calendar_state="completed" if cutoff is None or hi<=cutoff else "future" if lo>=cutoff else "ongoing"
        for slot in (1,2):
            device=slots.get(slot)
            reading=profile_reading(counters.get((device["id"],i)) if device else None,lo,hi)
            window=counter_window(reading)
            complete=calendar_state=="completed" and reading["status"]=="full" and window is not None and window[:2]==(lo,hi)
            if complete:
                observed[slot]=window[2]
                counter_sums[slot]["hours"]+=hours
                counter_sums[slot]["energy"]+=window[2]
            model=[potential[t][slot] for t in stamps if t in potential and slot in potential[t]]
            entry={"slot":slot,"counter_status":reading["status"],"resource_hours":len(model),"expected_hours":hours,
                   "state":calendar_state if calendar_state!="completed" else "matched" if complete and len(model)==hours else "counter_incomplete" if not complete else "resource_incomplete",
                   "archive_kwh":None,"poa_wh_m2":None,"specific_kwh_kwp":None,"scenario_kwh":None}
            if entry["state"]=="matched":
                entry.update(archive_kwh=float(window[2]),poa_wh_m2=sum(m["poa_wh_m2"] for m in model),
                    specific_kwh_kwp=sum(m["specific_kwh_kwp"] for m in model),
                    scenario_kwh=sum(m["scenario_kwh"] for m in model) if arrays[slot]["kwp"] is not None else None)
                accumulate(sums[slot],entry,hours)
            by_slot.append(entry)
        both=all(v["state"]=="matched" for v in by_slot)
        if both:
            for v in by_slot:accumulate(common[v["slot"]],v,hours)
        if len(observed)==2:
            for slot,value in observed.items():
                counter_common[slot]["hours"]+=hours
                counter_common[slot]["energy"]+=value
        result.append({"start":lo,"end":hi,"label":label,"local_key":local_key,"common":both,"arrays":by_slot,
                       **({"calendar_state":calendar_state,"counter_archive_kwh":{str(slot):observed.get(slot) for slot in (1,2)}} if cutoff is not None else {})})
    def counter_finish(acc,slot):
        kwp=arrays[slot]["kwp"]
        return {"hours":acc["hours"],"archive_kwh":acc["energy"] if acc["hours"] else None,
                "archive_specific_kwh_kwp":acc["energy"]/Decimal(str(kwp)) if acc["hours"] and kwp else None,
                "completed_coverage_pct":round(100*acc["hours"]/completed,4) if completed else None}
    return {"state":"available" if any(v["hours"] for v in sums.values()) else "no_matched_intervals",
            "source":"CAMS Radiation Service v4.6","temperature_source":"NASA POWER" if params["thermal"] else None,
            "scenario":params,"expected_hours":expected,"physical_efficiency_verified":False,"archive_provenance_verified":False,
            "arrays":[{"slot":s,"matched":finish(sums[s],s),"common":finish(common[s],s),
                       **({"counter_only":counter_finish(counter_sums[s],s),"common_counter_only":counter_finish(counter_common[s],s)} if cutoff is not None else {})} for s in (1,2)],
            **({"coverage_contract":"completed_intervals_v1","as_of_utc":cutoff,"completed_hours":completed,"ongoing_interval_hours":ongoing,"future_interval_hours":future} if cutoff is not None else {}),
            "buckets":result}


@app.get("/api/v1/weather/pv-comparison")
def solar_pv_comparison():
    import sqlite3
    from .solar_resource import optimization_parameters,hourly_potential
    from .pv_profile import arguments
    day,period=energy_profile_request()
    try:
        if day.year<2025:raise ValueError("year")
        params=optimization_parameters(arguments(request.args))
    except (OSError,ValueError,TypeError,OverflowError):
        abort(400,description="Некоректні параметри сценарію PV")
    buckets=profile_bounds(day,period)
    lo=int(buckets[0][0].replace(tzinfo=timezone.utc).timestamp())
    hi=int(buckets[-1][1].replace(tzinfo=timezone.utc).timestamp())
    cutoff=datetime.now(timezone.utc).replace(tzinfo=None) if request.args.get("coverage")=="completed-v1" else None
    resource_state="available"
    try:potential=hourly_potential(lo,hi,params)
    except (OSError,ValueError,sqlite3.Error,KeyError):
        if cutoff is None:return jsonify({"state":"unavailable","buckets":[]})
        potential={}
        resource_state="unavailable"
    # Geometry plane IDs are not physical device IDs.
    from .pv_profile import load_topology,inverter_potential
    try:
        topology=load_topology()
        if topology is not None:
            if request.args.get("basis")!="geometry_plane":
                abort(400,description="Потрібна явна геометрична модель PV")
            params,potential=inverter_potential(topology,params,potential)
        elif request.args.get("basis")=="geometry_plane":
            abort(400,description="Фізична топологія PV не налаштована")
    except (OSError,ValueError,TypeError,KeyError):
        abort(400,description="Для порівняння потрібні паспортні DC потужності площин без AC-лімітів площин")
    devices=parallel_registered_devices()
    counters={}
    read=hourly_counter_rows if period=="day" else profile_counter_rows
    for d in devices:
        for r in read(d["id"],["pv_energy_total"],buckets):
            counters[(d["id"],int(r["bucket"]))]=r
    return jsonify(serialize({"period":period,"date":day.date().isoformat(),
        **({"resource_state":resource_state} if cutoff is not None else {}),
        **pv_resource_comparison(buckets,devices,counters,potential,params,cutoff=cutoff)}))


@app.get("/api/v1/weather/pv-topology-history")
def solar_pv_topology_history():
    """Fixed installed-topology reference; separate from editable scenarios."""
    import sqlite3
    from . import pv_topology_forecast as tf, pv_profile as pv, solar_forecast as weather
    day,period=energy_profile_request()
    if period!="day" or day.year<2025:
        abort(400,description="Фізична модель PV: лише доба від 2025 року")
    buckets=profile_bounds(day,"day")
    cutoff=datetime.now(timezone.utc).replace(tzinfo=None)
    completed=[b for b in buckets if b[1]<=cutoff]
    base={"date":day.date().isoformat(),"period":"day","calendar_hours":len(buckets),
          "completed_hours":len(completed),"future_or_ongoing_hours":len(buckets)-len(completed),
          "model_basis":"physical_topology","physical_boundary_verified":False,
          "actual_mppt_energy_verified":False,"archive_provenance_verified":False,
          "provider_requests":False}
    if not completed:
        return jsonify({**base,"state":"unavailable","reason":"no_completed_hours","hours":[],"tracker_summary":[]})
    lo=int(completed[0][0].replace(tzinfo=timezone.utc).timestamp())
    hi=int(completed[-1][1].replace(tzinfo=timezone.utc).timestamp())
    try:
        topology,profile,site=pv.load_topology(),pv.load(),weather.load_config()
        if topology is None or profile is None or site is None:
            return jsonify({**base,"state":"unavailable","reason":"configuration_missing","hours":[],"tracker_summary":[]})
        report=tf.historical_model(topology,profile,site,lo,hi)
    except (OSError,ValueError,TypeError,sqlite3.Error,KeyError,ArithmeticError):
        return jsonify({**base,"state":"unavailable","reason":"resource_or_configuration_invalid","hours":[],"tracker_summary":[]})
    # Preserve per-inverter counter comparison separately from DC model.
    # No estimated MPPT energy is ever relabelled as measured output.
    comparison=None
    if report["state"]=="available":
        summary=pv.topology_summary(topology)
        params={"arrays":[{"slot":a["slot"],"kwp":a["kwp"]} for a in summary["inverters"]],
                "thermal":True,"basis":"physical_inverter","power_scope":"dc_pv_potential"}
        potential={}
        for h in report["hours"]:
            if h["state"]!="available":continue
            stamp=int(datetime.fromisoformat(h["start_utc"].replace("Z","+00:00")).timestamp())
            planes={p["plane"]:p["poa_wh_m2"] for p in h["planes"]}
            potential[stamp]={}
            for inv in h["inverters"]:
                slot=inv["slot"];kwp=params["arrays"][slot-1]["kwp"]
                poa=sum(planes[t["plane"]]*t["kwp"] for t in h["trackers"] if t["slot"]==slot)/kwp
                energy=inv["estimated_kwh"]
                potential[stamp][slot]={"poa_wh_m2":poa,"specific_kwh_kwp":energy/kwp,"scenario_kwh":energy}
        try:
            devices=parallel_registered_devices()
            counters={}
            for r in hourly_counter_batch_rows([(d["id"],["pv_energy_total"]) for d in devices],completed):
                counters[(r["device_id"],int(r["bucket"]))]=r
            comparison=pv_resource_comparison(completed,devices,counters,potential,params,cutoff=cutoff)
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
            LOGGER.warning("Physical PV historical counter comparison unavailable")
    return jsonify(serialize({**base,**report,"counter_comparison":comparison}))


@app.get("/api/v1/weather/poa/multiyear")
def solar_poa_multiyear():
    import sqlite3
    from .solar_resource import optimization_parameters,multiyear_optimization
    try:
        raw=request.args.get("years","")
        if not re.fullmatch(r"[0-9]{4}(?:,[0-9]{4}){1,2}",raw):
            raise ValueError("Invalid years")
        years=list(map(int,raw.split(",")))
        if years!=sorted(set(years)) or not all(2025<=y<=2100 for y in years):
            raise ValueError("Invalid years")
        from .pv_profile import arguments
        params=optimization_parameters(arguments(request.args))
    except (ValueError,TypeError,OverflowError):
        abort(400,description="Некоректні параметри багаторічної оптимізації")
    try:
        return jsonify(multiyear_optimization(years,params))
    except (OSError,ValueError,sqlite3.Error,KeyError):
        return jsonify({"state":"unavailable","arrays":[]})


@app.get("/api/v1/weather/poa/compare")
def solar_poa_compare():
    import sqlite3
    from .solar_resource import optimization_parameters,matched_year_report
    try:
        first=request.args.get("year","")
        second=request.args.get("compare_year","")
        if not re.fullmatch(r"[0-9]{4}",first) or not re.fullmatch(r"[0-9]{4}",second):
            raise ValueError("Invalid comparison years")
        years=int(first),int(second)
        if not all(2025<=y<=2100 for y in years) or years[0]==years[1]:
            raise ValueError("Invalid comparison years")
        from .pv_profile import arguments
        params=optimization_parameters(arguments(request.args))
    except (ValueError,TypeError,OverflowError):
        abort(400,description="Некоректні параметри міжрічного порівняння")
    try:
        return jsonify(matched_year_report(*years,params))
    except (OSError,ValueError,sqlite3.Error,KeyError):
        return jsonify({"state":"unavailable","years":list(years)})


def pv_site_accuracy(arrays,buckets,devices,predictions,now,diagnostics,site_location=None):
    """Provisional site totals on the intersection of exact hourly windows.

    Same archived forecast issue for both branches, complete counter boundaries,
    no long gaps. Do not average independent branch error statistics or infer
    physical DC/AC equivalence from the counter names.
    """
    from math import sqrt, isfinite
    zone=ZoneInfo("Europe/Kyiv")
    members={d["slot_no"]:d for d in devices}
    physical_pair=(set(members)=={1,2} and members[1]["id"]!=members[2]["id"] and
        all(d.get("member_verified")==1 and d.get("transport_verified")==1 and
            d.get("device_key")==f"deye_inverter_{slot}" for slot,d in members.items()))
    indexed=[{p["start"]:p for p in a["pairs"]} for a in arrays]
    excluded={}
    pairs=[]
    completed=0
    daylight_starts=set()
    predicted_positive=matched_predicted_positive=0
    def reject(reason):
        excluded[reason]=excluded.get(reason,0)+1
    for lo,hi,_,_ in buckets:
        stamp=int(lo.replace(tzinfo=timezone.utc).timestamp())
        if hi.replace(tzinfo=timezone.utc).timestamp()>now:continue
        completed+=1
        if site_location is not None:
            from .solar_resource import sun_vector
            if any(sun_vector(stamp+minute*60,*site_location)[2]>0 for minute in range(2,60,5)):
                daylight_starts.add(lo)
        pred=[predictions.get((s,stamp)) for s in (1,2)]
        if any(p is None for p in pred):
            reject("missing_pair_forecast");continue
        if pred[0]["issued_at"]!=pred[1]["issued_at"]:
            reject("different_forecast_issue");continue
        positive=sum(p["forecast_kwh"] for p in pred)>0
        predicted_positive+=int(positive)
        if not physical_pair:
            reject("physical_pair_unverified");continue
        a,b=(index.get(lo) for index in indexed)
        if a is None or b is None:
            reject("missing_exact_counter_pair");continue
        if any(p.get("max_gap_seconds") is None or not 0<=p["max_gap_seconds"]<=300 for p in (a,b)):
            reject("counter_gap_over_300s");continue
        actual=a["archive_kwh"]+b["archive_kwh"]
        forecast=a["forecast_kwh"]+b["forecast_kwh"]
        matched_predicted_positive+=int(positive)
        pairs.append({"start":lo,"end":hi,"issued_at_utc":a["issued_at_utc"],
                      "local_day":lo.replace(tzinfo=timezone.utc).astimezone(zone).date().isoformat(),
                      "archive_kwh":actual,"forecast_kwh":forecast,"error_kwh":forecast-actual})
    n=len(pairs)
    actual=sum(p["archive_kwh"] for p in pairs)
    forecast=sum(p["forecast_kwh"] for p in pairs)
    absolute=sum(abs(p["error_kwh"]) for p in pairs)
    capacity=diagnostics.get("physical_total_kwp")
    if not isinstance(capacity,(float,int)) or isinstance(capacity,bool) or not isfinite(capacity) or capacity<=0:
        capacity=None
    positive_pairs=[p for p in pairs if p["archive_kwh"]>0 and p["forecast_kwh"]>0]
    days=len({p["local_day"] for p in positive_pairs})
    coverage=100*matched_predicted_positive/predicted_positive if predicted_positive else None
    # Screening thresholds, not engineering certification or auto-tuning.
    sufficient=days>=5 and len(positive_pairs)>=24 and coverage is not None and coverage>=80
    physical_model=diagnostics.get("model_basis")=="physical_topology"
    calibration={"state":"candidate_data_sufficient" if sufficient and physical_model else "insufficient_candidate_data",
        "minimum_positive_days":5,"minimum_positive_hours":24,"minimum_predicted_positive_coverage_pct":80,
        "positive_matched_days":days,"positive_matched_hours":len(positive_pairs),
        "predicted_positive_hours":predicted_positive,"matched_predicted_positive_hours":matched_predicted_positive,
        "predicted_positive_coverage_pct":coverage,
        "physical_model":physical_model,"orientation_state":diagnostics.get("orientation_state"),
        "physical_boundary_verified":False,"calibration_ready":False,"automatic_adjustment":False}
    light=[p for p in pairs if p["start"] in daylight_starts]
    ln=len(light);la=sum(p["archive_kwh"] for p in light);lf=sum(p["forecast_kwh"] for p in light)
    le=sum(abs(p["error_kwh"]) for p in light)
    daylight={"state":"location_unavailable" if site_location is None else "available" if ln else "no_matched_hours",
        "method":"geometric_sun_up_5minute_midpoints","completed_hours":len(daylight_starts) if site_location is not None else None,
        "matched_hours":ln,"archive_kwh":la if ln else None,"forecast_kwh":lf if ln else None,
        "mae_kwh":le/ln if ln else None,"rmse_kwh":sqrt(sum(p["error_kwh"]**2 for p in light)/ln) if ln else None,
        "bias_kwh":(lf-la)/ln if ln else None,"wape_pct":100*le/la if ln and la>0 else None}
    return {"state":"available" if n else "no_matched_hours",
        "daylight":daylight,"method":"same_issue_exact_hour_pair_counter_estimate_v1","completed_hours":completed,
        "matched_hours":n,"excluded":excluded,"max_counter_gap_seconds":300,
        "physical_pair_registered":physical_pair,"aggregation_verified":False,"physical_boundary_verified":False,
        "archive_kwh":actual if n else None,"forecast_kwh":forecast if n else None,
        "mae_kwh":absolute/n if n else None,"rmse_kwh":sqrt(sum(p["error_kwh"]**2 for p in pairs)/n) if n else None,
        "bias_kwh":(forecast-actual)/n if n else None,"wape_pct":100*absolute/actual if n and actual>0 else None,
        "installed_kwp":capacity,"archive_specific_kwh_kwp":actual/capacity if n and capacity else None,
        "forecast_specific_kwh_kwp":forecast/capacity if n and capacity else None,
        "calibration":calibration,"pairs":pairs}


def pv_forecast_accuracy_report(buckets,devices,counters,predictions,now,lead_band="all",diagnostics=None,site_location=None):
    """Only complete measured-archive counter windows and prior forecasts."""
    from math import sqrt
    slots={d["slot_no"]:d["id"] for d in devices}
    result=[]
    for slot in (1,2):
        pairs=[];forecast_hours=0;completed=0;unmatched={}
        for i,(lo,hi,label,local_key) in enumerate(buckets):
            start=int(lo.replace(tzinfo=timezone.utc).timestamp())
            if hi.replace(tzinfo=timezone.utc).timestamp()>now:continue
            completed+=1
            pred=predictions.get((slot,start))
            if pred is None:continue
            forecast_hours+=1
            reading=profile_reading(counters.get((slots.get(slot),i)),lo,hi)
            window=counter_window(reading)
            if reading["status"]!="full" or not window or window[:2]!=(lo,hi):
                reason="device_unregistered" if slot not in slots else reading["status"] if reading["status"]!="full" else "invalid_window"
                unmatched[reason]=unmatched.get(reason,0)+1
                continue
            actual=float(window[2]);forecast=pred["forecast_kwh"]
            pairs.append({"start":lo,"end":hi,"local_key":local_key,"issued_at_utc":datetime.fromtimestamp(pred["issued_at"],timezone.utc).isoformat(),
                          "lead_hours":round((start-pred["issued_at"])/3600,4),
                          "archive_kwh":actual,"forecast_kwh":forecast,"error_kwh":forecast-actual,
                          "max_gap_seconds":reading.get("max_gap_seconds")})
        n=len(pairs)
        actual=sum(p["archive_kwh"] for p in pairs)
        forecast=sum(p["forecast_kwh"] for p in pairs)
        absolute=sum(abs(p["error_kwh"]) for p in pairs)
        result.append({"slot":slot,"completed_hours":completed,"forecast_hours":forecast_hours,"matched_hours":n,
                       "no_forecast_hours":completed-forecast_hours,"unmatched_forecast_hours":forecast_hours-n,
                       "unmatched_reasons":unmatched,
                       "archive_kwh":actual if n else None,"forecast_kwh":forecast if n else None,
                       "mae_kwh":absolute/n if n else None,
                       "rmse_kwh":sqrt(sum(p["error_kwh"]**2 for p in pairs)/n) if n else None,
                       "bias_kwh":(forecast-actual)/n if n else None,"wape_pct":100*absolute/actual if n and actual>0 else None,
                       "pairs":pairs})
    return {"state":"available" if any(a["matched_hours"] for a in result) else "no_matched_hours",
            "minimum_lead_hours":3,"lead_band":lead_band,"archive_provenance_verified":False,"arrays":result,
            "site":pv_site_accuracy(result,buckets,devices,predictions,now,diagnostics or {},site_location)}

@app.get("/api/v1/weather/pv-forecast/accuracy")
def independent_pv_forecast_accuracy():
    from .pv_forecast import forecast_history_details,LEAD_BANDS
    day,period=energy_profile_request()
    if period!="day":abort(400,description="Оцінка прогнозу: лише доба")
    now=datetime.now(timezone.utc).timestamp()
    lead_band=request.args.get("lead_band","all")
    if lead_band not in LEAD_BANDS:abort(400,description="Некоректний горизонт прогнозу")
    days=request.args.get("days","1")
    if days not in ("1","7"):abort(400,description="Оцінка прогнозу: 1 або 7 діб")
    days=int(days)
    first=day-timedelta(days=days-1)
    state,predictions,diagnostics=forecast_history_details(now,lead_band=lead_band)
    buckets=[b for i in range(days) for b in profile_bounds(first+timedelta(days=i),"day")]
    devices=parallel_registered_devices() if predictions else []
    counters={}
    if any((slot,int(lo.replace(tzinfo=timezone.utc).timestamp())) in predictions for slot in (1,2) for lo,_,_,_ in buckets):
        for d in devices:
            for r in hourly_counter_rows(d["id"],["pv_energy_total"],buckets):
                counters[(d["id"],int(r["bucket"]))]=r
    from .solar_forecast import load_config as load_site_config
    try:
        site=load_site_config()
        location=(site["latitude"],site["longitude"]) if site else None
    except (OSError,ValueError,TypeError,KeyError):
        location=None
    report=pv_forecast_accuracy_report(buckets,devices,counters,predictions,now,lead_band,diagnostics,location)
    return jsonify(serialize({"date":day.date().isoformat(),"from_date":first.date().isoformat(),
        "days":days,"history_state":state,"history_diagnostics":diagnostics,**report}))

@app.get("/api/v1/weather/pv-forecast")
def independent_pv_forecast():
    from .pv_forecast import forecast, peek_forecast
    if request.args.get("cached") == "1":
        # Overview consumes only the existing scheduled publication; no provider
        # refresh, cache lock or cache write is allowed on this request.
        result = peek_forecast()
        return jsonify({**result, "arrays": result.get("arrays", [])})
    return jsonify(forecast())


@app.get("/api/v1/solar-forecast")
def solar_forecast():
    from .solar_forecast import forecast
    return jsonify(forecast())


@app.get("/api/v1/history/range")
def history_range():
    """Bounded historical export, preserving the selected Deye device."""
    key = checked_key()
    start = checked_utc("start")
    end = checked_utc("end")
    seconds = (end-start).total_seconds()
    if seconds <= 0 or seconds > 31*86400:
        abort(400, description="Діапазон має бути 1 секунда — 31 доба")
    if request.args.get("net")=="1" and request.args.get("method")=="paired-v1":
        from .paired_history import load_history as load_paired_history, MAX_WINDOW
        if key not in ("pv_power","battery_power","grid_power","load_power","battery_soc"):
            abort(400,description="Непідтримуваний парний показник")
        if end-start>MAX_WINDOW or any(request.args.get(k) for k in ("device","around","before")):
            abort(400,description="Парний архів: до 10 хвилин, без вибору пристрою")
        try:
            report=load_paired_history(open_db,parallel_registered_devices(),start,end)
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
            LOGGER.warning("Paired history unavailable")
            report={"state":"unavailable","reason":"archive_read_or_budget_unavailable",
                    "points":[],"aggregation_verified":False,"physical_loss_verified":False}
        return jsonify(serialize({"data_source":"mysql","signal_key":key,
                                  "scope":"physical_paired_history",**report}))
    if request.args.get("net")=="1":
        from .common_power_history import load_history, MAX_WINDOW
        if key not in ("pv_power","battery_power","grid_power","load_power"):
            abort(400,description="Непідтримуваний спільний показник")
        if end-start>MAX_WINDOW or any(request.args.get(k) for k in ("device","around","before")):
            abort(400,description="Спільний архів: до 25 годин, без вибору окремого пристрою")
        try:
            if request.args.get("method")=="aligned-v1":
                devices=parallel_registered_devices()
                def live(lo,hi):
                    return load_history(open_db,devices,lo,hi,aligned=True)
                report=None
                cache_file=os.environ.get("RAKURS_HISTORY_CACHE_FILE")
                if cache_file:
                    from .history_cache import cached_report,replay_events
                    report=cached_report(cache_file,live,start,end,
                                         one("SELECT UTC_TIMESTAMP(6) AS utc")["utc"],
                                         utc_grid=request.args.get("grid")=="utc5",
                                         replay_probe=lambda a,b,t:replay_events(open_db,a,b,t))
                if report is None:
                    # A cache miss must preserve the requested UTC grid, too.
                    report=(load_history(open_db,devices,start,end,aligned=True,utc_grid=True)
                            if request.args.get("grid")=="utc5" else live(start,end))
            else:
                report=load_history(open_db,parallel_registered_devices(),start,end)
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
            LOGGER.warning("Common power history unavailable")
            report={"state":"unavailable","reason":"archive_read_or_budget_unavailable",
                    "buckets":[],"estimated":True,"aggregation_verified":False,
                    "physical_loss_verified":False}
        payload=serialize({"data_source":"mysql","signal_key":key,
                           "scope":"common_eight_stream_history",**report})
        if request.args.get("method")=="aligned-v1" and request.args.get("format")=="common-compact-v1":
            payload=timed_stage("commonpack",compact_common_history,payload)
        return jsonify(payload)
    timeline = request.args.get("purpose") == "state-timeline-v1"
    if timeline and (seconds > 7*86400+0.001 or request.args.get("around") or request.args.get("resolution") or request.args.get("net")):
        abort(400,description="Історія станів: сирі записи, до 7 діб")
    page_size = 5000 if timeline else MAX_HISTORY
    around=checked_utc("around") if request.args.get("around") else None
    before=checked_utc("before") if request.args.get("before") else None
    if before is not None and not start<before<=end:
        abort(400,description="Некоректний курсор архіву")
    if around is not None and (before is not None or not start<=around<=end):
        abort(400,description="Некоректний центр архіву")
    if key in FIELD_HISTORY_KEYS:
        return jsonify({"data_source":"mysql",**field_history_payload(
            field_history_device(),key,start,end,auto=request.args.get("resolution")=="auto" and before is None,
            before=before,around=around,page_size=page_size)})
    selected = selected_overview_device_id()
    if selected is None:
        return jsonify({"data_source":"mysql","signal_key":key,
                        "points":[],"truncated":False})
    if around is not None:
        at = around
        sql = ("SELECT m.observed_at_utc,m.value_decimal,m.quality,s.unit,m.ingest_source FROM rakurs_samples m "
               "JOIN rakurs_signals s ON s.id=m.signal_id WHERE m.device_id=%s AND s.signal_key=%s ")
        preceding = rows(sql+"AND m.observed_at_utc BETWEEN %s AND %s AND m.observed_at_utc<=%s "
                         "ORDER BY m.observed_at_utc DESC LIMIT 4",(selected,key,start,end,at))
        following = rows(sql+"AND m.observed_at_utc BETWEEN %s AND %s AND m.observed_at_utc>%s "
                         "ORDER BY m.observed_at_utc LIMIT 3",(selected,key,start,end,at))
        return jsonify({"data_source":"mysql","signal_key":key,"primary_device_id":selected,
                        "start":serialize(start),"end":serialize(end),"resolution":"raw_neighbors",
                        "points":serialize(preceding[::-1]+following)})
    if request.args.get("resolution") == "auto" and before is None:
        return jsonify({"data_source":"mysql","signal_key":key,"primary_device_id":selected,
                        **chart_payload(selected,key,start,end)})
    data=rows(
        "SELECT m.observed_at_utc,m.value_decimal,m.raw_value,m.quality,s.unit,m.ingest_source "
        "FROM rakurs_samples AS m "
        "JOIN rakurs_signals AS s ON s.id=m.signal_id "
        "WHERE m.device_id=%s AND s.signal_key=%s "
        "AND m.observed_at_utc >= %s AND m.observed_at_utc <= %s "
        + ("AND m.observed_at_utc < %s " if before is not None else "") +
        "ORDER BY m.observed_at_utc DESC LIMIT %s",
        (selected,key,start,end)+((before,) if before is not None else ())+(page_size+1,))
    truncated=len(data)>page_size
    result=data[:page_size]
    result.reverse()
    return jsonify({"data_source":"mysql","signal_key":key,
                    "points":serialize(result),"truncated":truncated,
                    "next_before":serialize(result[0]["observed_at_utc"]) if truncated and result else None,
                    "primary_device_id":selected,
                    "start":serialize(start),"end":serialize(end)})


@app.get("/api/v1/alerts/timeline-rules")
def timeline_rules():
    from .alert_monitor import load_rules
    return jsonify({"rules":list(load_rules().values())})


@app.get("/api/v1/alerts")
def alerts():
    from .alert_monitor import public_status
    return jsonify(public_status())


@app.get("/api/v1/alerts/incidents")
def operational_incidents():
    import sqlite3
    from .alert_monitor import incident_history
    def number(name):
        raw=request.args.get(name)
        if raw is None:
            return None
        if not re.fullmatch(r"[0-9]{1,19}",raw):
            abort(400,description="Некоректний курсор інцидентів")
        return int(raw)
    try:
        return jsonify(incident_history(snapshot=number("snapshot"),before=number("before"),
                                        kind=request.args.get("kind",""),search=request.args.get("q","").strip(),
                                        limit=number("limit") if "limit" in request.args else 50))
    except ValueError:
        abort(400,description="Некоректні параметри журналу інцидентів")
    except (OSError,sqlite3.Error,TypeError,KeyError):
        LOGGER.warning("Operational incident journal unavailable")
        return jsonify({"state":"unavailable","events":[]}),503


@app.get("/api/v1/alerts/channels")
def channel_incidents():
    from .archive_integrity import channel_day
    try:
        day = datetime.strptime(request.args.get("day",""),"%Y-%m-%d").date()
        if not 2000 <= day.year <= 2100:
            raise ValueError
    except ValueError:
        abort(400,description="Оберіть добу для аналізу опитувань")
    try:
        report = channel_day(conn(),parallel_registered_devices(),day)
        return jsonify(serialize({"data_source":"mysql",**report}))
    except (pymysql.MySQLError,TimeoutError,ValueError,TypeError,KeyError,ArithmeticError):
        LOGGER.warning("Channel incident journal unavailable")
        return jsonify({"state":"unavailable","reason":"archive_read_or_budget_unavailable"})


@app.get("/api/v1/battery/paired-day")
def battery_paired_day():
    from .archive_integrity import channel_day
    try:
        day = datetime.strptime(request.args.get("day",""),"%Y-%m-%d").date()
        if not 2000 <= day.year <= 2100:
            raise ValueError
    except ValueError:
        abort(400,description="Оберіть добу для статистики АКБ")
    try:
        report = channel_day(conn(),parallel_registered_devices(),day,battery=True)
        return jsonify(serialize({"data_source":"mysql",**report}))
    except (pymysql.MySQLError,TimeoutError,ValueError,TypeError,KeyError,ArithmeticError):
        LOGGER.warning("Paired battery day unavailable")
        return jsonify({"state":"unavailable","reason":"archive_read_or_budget_unavailable"})


@app.get("/api/v1/events")
def events():
    offset, limit = parallel_page_options(100)
    severity = request.args.get("severity","")
    if severity not in {"","info","warning","critical"}:
        abort(400,description="Некоректний рівень події")
    device = request.args.get("device","")
    if device and not KEY_RE.fullmatch(device):
        abort(400,description="Некоректний пристрій")
    cursor_mode = request.args.get("method") == "keyset-v1"
    if cursor_mode and offset:
        abort(400,description="Курсорна пагінація не використовує OFFSET")
    search = request.args.get("q","").strip()
    if len(search)>120 or any(ord(c)<32 for c in search):
        abort(400,description="Некоректний пошук подій")
    filters, args = [], []
    if search:
        literal = "%" + search.replace("!","!!").replace("%","!%").replace("_","!_") + "%"
        filters.append("(e.message LIKE %s ESCAPE '!' OR e.event_code LIKE %s ESCAPE '!')")
        args.extend((literal,literal))
    if device:
        filters.append("d.device_key=%s"); args.append(device)
    if severity:
        levels = {"critical":("error","critical","alarm"),"warning":("warning","warn"),"info":("info",)}[severity]
        filters.append("LOWER(e.severity) IN ("+",".join(["%s"]*len(levels))+")"); args.extend(levels)
    if request.args.get("start"):
        filters.append("e.observed_at_utc >= %s"); args.append(checked_utc("start"))
    if request.args.get("end"):
        filters.append("e.observed_at_utc <= %s"); args.append(checked_utc("end"))
    if cursor_mode:
        def unsigned(name, minimum):
            raw=request.args.get(name,"")
            if not re.fullmatch(r"[0-9]{1,20}",raw) or not minimum<=int(raw)<=18446744073709551615:
                abort(400,description="Некоректний курсор подій")
            return int(raw)
        has_snapshot="snapshot" in request.args
        has_id="before_id" in request.args
        has_time="before_at" in request.args
        if has_id!=has_time or (has_id and not has_snapshot):
            abort(400,description="Неповний курсор подій")
        snapshot=unsigned("snapshot",0) if has_snapshot else int(one("SELECT COALESCE(MAX(id),0) AS id FROM rakurs_device_events")["id"])
        filters.append("e.id <= %s");args.append(snapshot)
        if has_id:
            before_id=unsigned("before_id",1)
            if before_id>snapshot:
                abort(400,description="Курсор поза межами вибірки")
            before=checked_utc("before_at")
            filters.append("(e.observed_at_utc < %s OR (e.observed_at_utc = %s AND e.id < %s))")
            args.extend((before,before,before_id))
        where="WHERE "+" AND ".join(filters)+" "
        result=rows("SELECT /*+ MAX_EXECUTION_TIME(3500) */ e.id,e.observed_at_utc,e.severity,e.event_code,e.message,d.device_key "
                    "FROM rakurs_device_events AS e JOIN rakurs_devices AS d ON d.id=e.device_id "
                    +where+"ORDER BY e.observed_at_utc DESC,e.id DESC LIMIT %s",tuple(args)+(limit+1,))
        items=[dict(r,id=str(r["id"])) for r in result[:limit]]
        more=len(result)>limit
        next_cursor={"before_at":items[-1]["observed_at_utc"],"before_id":items[-1]["id"]} if more else None
        return jsonify(serialize(dict(data_source="mysql",method="keyset-v1",events=items,
                                      snapshot=str(snapshot),limit=limit,has_more=more,next_cursor=next_cursor)))
    where = "WHERE "+" AND ".join(filters)+" " if filters else ""
    result = rows(
        "SELECT e.observed_at_utc,e.severity,e.event_code,e.message,"
        "d.device_key FROM rakurs_device_events AS e "
        "JOIN rakurs_devices AS d ON d.id=e.device_id "
        + where + "ORDER BY e.observed_at_utc DESC,e.id DESC LIMIT %s OFFSET %s",
        tuple(args)+(limit+1,offset)
    )
    return jsonify({"data_source": "mysql", "events": serialize(result[:limit]),
                    "limit":limit,"offset":offset,"has_more":len(result)>limit})


@app.get("/api/v1/devices")
def devices():
    result = rows(
        "SELECT device_key,kind,model,commissioned_at_utc "
        "FROM rakurs_devices ORDER BY device_key LIMIT 100"
    )
    return jsonify({"data_source": "mysql", "devices": serialize(result)})


@app.get("/api/v1/batches")
def batches():
    result = rows(
        "SELECT b.started_at_utc,b.finished_at_utc,b.received_count,"
        "b.accepted_count,b.rejected_count,b.status,b.error_code,d.device_key "
        "FROM rakurs_ingest_batches AS b "
        "JOIN rakurs_devices AS d ON d.id=b.device_id "
        "ORDER BY b.started_at_utc DESC LIMIT 50"
    )
    return jsonify({"data_source": "mysql", "batches": serialize(result)})

# Parallel group: observation only. Do not infer physical wiring from Modbus
# addresses, and do not sum values across devices until provenance is verified.
def parallel_registered_devices(read_rows=None):
    """Two Deye slots from MySQL, irrespective of legacy import classification.

    Prefer physical registrations when an archive and live device occupy
    the same slot. Rows are never treated as verified electrical topology.
    """
    read_rows=rows if read_rows is None else read_rows
    entries = read_rows(
        "SELECT d.id,d.device_key,d.kind,d.model,d.serial_number,"
        "pm.slot_no,pm.parallel_role,pm.modbus_address,"
        "pm.member_verified,pm.transport_verified "
        "FROM rakurs_devices AS d "
        "JOIN rakurs_parallel_members AS pm ON pm.device_id=d.id "
        "JOIN rakurs_parallel_groups AS pg ON pg.id=pm.group_id "
        "WHERE d.model LIKE %s AND pg.group_key=%s "
        "ORDER BY pm.slot_no,"
        "CASE WHEN pm.member_kind='physical' AND pm.member_verified=1 THEN 0 "
        "WHEN pm.member_kind='physical' THEN 1 ELSE 2 END,"
        "CASE WHEN d.kind='inverter' THEN 0 ELSE 1 END,"
        "d.id LIMIT 20",
        ("%" + PARALLEL_MODEL + "%", "deye_sun20k_parallel_shared_battery"),
    )
    result = []
    seen = set()
    for item in entries:
        slot = item.get("slot_no")
        if slot not in seen and slot in (1, 2):
            result.append(item)
            seen.add(slot)
    return result


@app.get("/api/v1/parallel")
def parallel_topology():
    devices = parallel_registered_devices()
    return jsonify({
        "data_source": "mysql",
        "profile": "deye_sun20k_sg05lp3_eu_sm2_parallel2_shared_battery",
        "snapshot_api": 1,
        **describe_topology(devices),
    })


def parallel_selected_device():
    key = request.args.get("device", "")
    if not KEY_RE.fullmatch(key):
        abort(400, description="Оберіть зареєстрований інвертор")
    devices = parallel_registered_devices()
    found = next((item for item in devices if item["device_key"] == key), None)
    if found is None:
        abort(404, description="Інвертор не зареєстровано у профілі")
    return found


def archive_signal_evidence(rows_sql,include_reference=False):
    """Annotate exact retained evidence, not a new CRC or physical validation."""
    evidence=(
        " FROM rakurs_decoded_evidence e FORCE INDEX (ix_decoder_evidence_signal) "
        "STRAIGHT_JOIN rakurs_modbus_field_samples fs ON fs.device_id=e.device_id "
        "AND fs.field_id=e.field_id AND fs.observed_at_utc=e.observed_at_utc "
        "AND fs.quality='good' AND fs.ingest_source='rakurs_verified_decoder' "
        "AND fs.value_decimal IS NOT NULL "
        "STRAIGHT_JOIN rakurs_modbus_frames f ON f.id=e.frame_id AND f.poll_id=e.poll_id "
        "AND f.device_id=e.device_id AND f.captured_at_utc=e.observed_at_utc "
        "AND f.status='ok' AND f.function_code IN (3,4) "
        "STRAIGHT_JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id "
        "AND p.quality='good' AND p.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
        "STRAIGHT_JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
        "WHERE e.device_id=c.device_id AND e.signal_id=c.signal_id "
        "AND e.observed_at_utc=c.observed_at_utc AND e.mapping_revision IS NOT NULL")
    eligible="c.ingest_source='rakurs_verified_decoder' AND c.quality='good' AND c.value_decimal IS NOT NULL"
    ref=""
    if include_reference:
        ref=(",CASE WHEN "+eligible+" THEN (SELECT JSON_OBJECT("
             "'field_id',e.field_id,'frame_id',e.frame_id,'poll_id',e.poll_id,'mapping_revision',e.mapping_revision)"+
             evidence+" ORDER BY e.field_id,e.frame_id,e.poll_id LIMIT 1) ELSE NULL END AS archive_reference")
    return ("SELECT c.*,CASE WHEN c.ingest_source='rakurs_verified_decoder' THEN CASE WHEN "+
            eligible+" AND EXISTS (SELECT 1"+evidence+") THEN 'recorded' ELSE 'missing_or_mismatched' END "+
            "ELSE 'legacy_or_other' END AS archive_evidence_state"+ref+" FROM ("+rows_sql+") AS c")


# A native browser download, independent of the chart and wide client CSV.
# The stream has an explicit completion row; partial files are not valid exports.
ENGINEERING_EXPORT_LIMIT=250000
ENGINEERING_EXPORT_PAGE=500
ENGINEERING_EXPORT_SECONDS=45
ENGINEERING_EXPORT_COLUMNS=("record_type","device_key","slot","signal_key","observed_at_utc",
    "unit","value_decimal","quality","ingest_source","raw_value","archive_evidence_state",
    "field_key","mapping_revision","archive_reference","export_state","expected_records","written_records")


def engineering_csv_cell(value,numeric=False):
    value=serialize(value)
    text="" if value is None else str(value)
    if numeric:
        try:
            if Decimal(text).is_finite():
                return text
        except (ArithmeticError,ValueError):
            pass
    # Spreadsheet formula injection protection for arbitrary archived text.
    if re.match(r"^[\s\x00-\x1f]*[=+@-]|^[\t\r\n]",text):
        text="'"+text
    return text


def engineering_csv_stream(sources,expected,read_page,clock=monotonic,deadline=None):
    """Bound memory to one page; preserve every source timestamp and exact decimal.

    The caller owns the read-only snapshot. No inferred samples or physical
    verification. A complete footer is emitted only after all counted rows.
    """
    import csv
    import io
    buffer=io.StringIO(newline="")
    writer=csv.writer(buffer,quoting=csv.QUOTE_ALL,lineterminator="\r\n")
    def line(values):
        writer.writerow(values)
        result=buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)
        return result
    yield "\ufeff"+line(ENGINEERING_EXPORT_COLUMNS)
    written=0
    deadline=clock()+ENGINEERING_EXPORT_SECONDS if deadline is None else deadline
    reason="complete"
    try:
        for device,key,count in sources:
            before=None
            previous=None
            actual=0
            while actual<count:
                if clock()>deadline:
                    raise TimeoutError("export deadline")
                page=read_page(device,key,before)
                points=page["points"]
                if not points or len(points)>ENGINEERING_EXPORT_PAGE:
                    raise ValueError("empty or oversized page")
                chunk=[]
                page_count=0
                # API pages are ascending; native file is grouped by source
                # with strictly descending observation timestamps.
                for p in reversed(points):
                    t=serialize(p["observed_at_utc"])
                    if not isinstance(t,str):
                        raise ValueError("invalid timestamp")
                    at=datetime.fromisoformat(t.replace("Z","+00:00"))
                    if at.utcoffset()!=timedelta(0) or (previous is not None and at>=previous):
                        raise ValueError("nonmonotonic timestamp")
                    previous=at
                    page_count+=1
                    if actual+page_count>count or written+page_count>expected or written+page_count>ENGINEERING_EXPORT_LIMIT:
                        raise ValueError("snapshot count mismatch")
                    field=key in FIELD_HISTORY_KEYS
                    evidence=p.get("archive_evidence_state","not_checked")
                    reference=p.get("archive_reference")
                    if field or evidence=="recorded":
                        ref=json.loads(reference) if isinstance(reference,str) else reference
                        if (not isinstance(ref,dict) or not all(ref.get(k) for k in
                            ("field_id","poll_id","frame_id","mapping_revision"))):
                            raise ValueError("missing retained proof reference")
                        reference=json.dumps(ref,ensure_ascii=False,separators=(",",":"))
                    values=("sample",device["device_key"],device["slot_no"],key,t,p.get("unit"),
                            p.get("value_decimal"),p.get("quality"),p.get("ingest_source"),
                            p.get("raw_value"),("current_binding_filtered" if field else
                            p.get("archive_evidence_state","not_checked")),
                            FIELD_HISTORY_KEYS.get(key),p.get("mapping_revision"),reference,"","","")
                    chunk.append(line([engineering_csv_cell(v,i in (2,6)) for i,v in enumerate(values)]))
                next_before=page.get("next_before")
                if page.get("truncated"):
                    if not next_before or serialize(next_before)!=t or actual+page_count>=count:
                        raise ValueError("invalid export cursor")
                    before=datetime.fromisoformat(t.replace("Z","+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
                elif actual+page_count!=count:
                    raise ValueError("short page")
                if clock()>deadline:
                    raise TimeoutError("export deadline")
                actual+=page_count
                written+=page_count
                yield "".join(chunk)
        if written!=expected:
            raise ValueError("total count mismatch")
    except (pymysql.MySQLError,ValueError,TypeError,KeyError,ArithmeticError,TimeoutError,OSError):
        LOGGER.warning("Engineering archive export incomplete")
        reason="incomplete"
    yield line(["export_end"]+[""]*(len(ENGINEERING_EXPORT_COLUMNS)-4)+[reason,expected,written])


@app.get("/api/v1/archive/engineering.csv")
def engineering_archive_export():
    from flask import Response
    if request.method!="GET":abort(405)
    start,end=checked_utc("start"),checked_utc("end")
    requested=request.args.getlist("s")
    if (not start<end<=start+timedelta(days=31) or not 1<=len(requested)<=8
            or len(set(requested))!=len(requested)):
        abort(400,description="Експорт: 1–8 унікальних серій, до 31 доби")
    pairs=[]
    for item in requested:
        parts=item.split("/")
        if len(parts)!=2 or not all(KEY_RE.fullmatch(x) for x in parts):
            abort(400,description="Некоректна архівна серія")
        pairs.append(parts)
    export_lock_fd=_acquire_engineering_export_lock()
    if export_lock_fd is None:
        abort(429,description="Інший інженерний експорт уже виконується")
    # The WSGI response may outlive the Flask request/app context. The stream
    # owns this dedicated connection and never reads via g.mysql.
    db=None
    released=False
    def release():
        nonlocal released
        if released:
            return
        released=True
        try:
            if db is not None and db.open:
                try:
                    db.rollback()
                except (pymysql.MySQLError,OSError):
                    LOGGER.warning("Engineering export read-only rollback unavailable")
                finally:
                    try:
                        if db.open:db.close()
                    except (pymysql.MySQLError,OSError):
                        LOGGER.warning("Engineering export connection close unavailable")
        finally:
            _release_engineering_export_lock(export_lock_fd)
    def query(sql,params=(),single=False):
        with db.cursor() as c:
            c.execute(sql,params)
            return c.fetchone() if single else list(c.fetchall())
    def read_rows(sql,params=()):
        return query(sql,params)
    def read_one(sql,params=()):
        return query(sql,params,True)
    started=monotonic()
    try:
        db=open_db()
        # Keep one consistent read-only snapshot for counts and cursor pages.
        with db.cursor() as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        devices={d["device_key"]:d for d in parallel_registered_devices(read_rows=read_rows)}
        sources=[]
        expected=0
        def raw_where(device,key,before=None):
            sql=(" FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
                 "WHERE m.device_id=%s AND s.signal_key=%s AND m.observed_at_utc BETWEEN %s AND %s")
            params=(device["id"],key,start,end)
            if before is not None:
                sql+=" AND m.observed_at_utc<%s"
                params+=(before,)
            return sql,params
        for dk,key in pairs:
            d=devices.get(dk)
            if d is None or (key.startswith("bms_") and d["slot_no"]!=1):
                abort(400,description="Неприпустиме джерело архівної серії")
            if key in FIELD_HISTORY_KEYS:
                count_report=field_history_payload(d,key,start,end,count_only=True,read_rows=read_rows,read_one=read_one)
                if count_report.get("state") in ("unavailable","not_applicable"):
                    abort(409,description="Непідтверджене джерело поля")
                count=count_report["sample_count"]
            else:
                if not read_one("SELECT id FROM rakurs_signals WHERE signal_key=%s",(key,)):
                    abort(400,description="Невідомий сигнал")
                where,args=raw_where(d,key)
                count=int(read_one("SELECT /*+ MAX_EXECUTION_TIME(1500) */ COUNT(*) AS n"+where,args)["n"])
            expected+=count
            if expected>ENGINEERING_EXPORT_LIMIT:
                abort(413,description="Зменште період: до 250 000 записів")
            if monotonic()-started>8:
                abort(503,description="Ліміт підготовки експорту")
            sources.append((d,key,count))
        def page(device,key,before):
            if key in FIELD_HISTORY_KEYS:
                return field_history_payload(device,key,start,end,before=before,page_size=ENGINEERING_EXPORT_PAGE,engineering=True,read_rows=read_rows,read_one=read_one)
            where,args=raw_where(device,key,before)
            sql=("SELECT m.device_id,s.id AS signal_id,s.signal_key,s.unit,m.observed_at_utc,"
                 "m.value_decimal,m.raw_value,m.quality,m.ingest_source"+where+
                 " ORDER BY m.observed_at_utc DESC LIMIT %s")
            data=read_rows(archive_signal_evidence(sql,include_reference=True)+" ORDER BY observed_at_utc DESC",args+(ENGINEERING_EXPORT_PAGE+1,))
            truncated=len(data)>ENGINEERING_EXPORT_PAGE
            points=list(reversed(data[:ENGINEERING_EXPORT_PAGE]))
            return {"points":points,"truncated":truncated,
                    "next_before":serialize(points[0]["observed_at_utc"]) if truncated else None}
        def body():
            try:
                yield from engineering_csv_stream(sources,expected,page,deadline=started+ENGINEERING_EXPORT_SECONDS)
            finally:
                release()
        response=Response(body(),mimetype="text/csv",
                    headers={"Content-Disposition":"attachment; filename=rakurs-engineering-archive.csv",
                             "X-Accel-Buffering":"no","X-RAKURS-Expected-Records":str(expected)})
        # Also release if a WSGI server closes an unstarted generator.
        response.call_on_close(release)
        return response
    except BaseException:
        release()
        raise


# Local-series diagnostics use actual stored records, never downsampled
# chart points. The caller-selected threshold is diagnostic, not a universal
# expected polling cadence or a physical communications verdict.
ARCHIVE_COVERAGE_MAX_ROWS=20000
ARCHIVE_COVERAGE_MAX_HOURS=25


def archive_series_coverage(points,start,end,gap_seconds):
    threshold=timedelta(seconds=gap_seconds)
    previous=None
    first=None
    valid=0
    qualities={}
    gaps=[]
    gap_count=0
    gap_duration_us=0
    longest_us=0
    for p in points:
        t=p["observed_at_utc"]
        if isinstance(t,str):
            t=datetime.fromisoformat(t.replace("Z","+00:00"))
        if t.tzinfo is not None:
            t=t.astimezone(timezone.utc).replace(tzinfo=None)
        if not start<=t<=end or (previous is not None and t<=previous):
            raise ValueError("Invalid coverage timestamp order")
        if first is None:
            first=t
        if previous is not None:
            delta=t-previous
            if delta>threshold:
                duration_us=delta//timedelta(microseconds=1)
                gap_count+=1
                gap_duration_us+=duration_us
                longest_us=max(longest_us,duration_us)
                gaps.append({"after_utc":previous,"before_utc":t,"duration_us":duration_us})
                gaps.sort(key=lambda g:(-g["duration_us"],g["after_utc"]))
                del gaps[20:]
        previous=t
        q=str(p.get("quality") or "unknown")
        qualities[q]=qualities.get(q,0)+1
        try:
            if Decimal(str(p.get("value_decimal"))).is_finite():valid+=1
        except (ArithmeticError,ValueError):
            pass
    return {"method":"stored_timestamp_gaps_v1","start":start,"end":end,
            "gap_threshold_seconds":gap_seconds,"record_count":len(points),
            "finite_count":valid,"quality_counts":qualities,
            "first_at":first,"last_at":previous,
            "leading_unobserved_us":(first-start)//timedelta(microseconds=1) if first else None,
            "trailing_unobserved_us":(end-previous)//timedelta(microseconds=1) if previous else None,
            "interior_gap_count":gap_count,"interior_gap_duration_us":gap_duration_us,
            "longest_interior_gap_us":longest_us,"largest_gaps":gaps,
            "physical_verified":False,"expected_poll_count":None}


@app.get("/api/v1/archive/series-coverage")
def archive_series_coverage_route():
    key=checked_key()
    start,end=checked_utc("start"),checked_utc("end")
    raw_threshold=request.args.get("gap_seconds","120")
    if raw_threshold not in ("60","120","300","900") or not start<end<=start+timedelta(hours=ARCHIVE_COVERAGE_MAX_HOURS):
        abort(400,description="Покриття: до 25 годин; поріг 60, 120, 300 або 900 секунд")
    threshold=int(raw_threshold)
    db=conn()
    try:
        with db.cursor() as c:
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        if key in FIELD_HISTORY_KEYS:
            data=field_history_payload(field_history_device(),key,start,end,page_size=ARCHIVE_COVERAGE_MAX_ROWS)
            if data.get("state") in ("unavailable","not_applicable"):
                return jsonify({"state":"unavailable","reason":data.get("reason")}),409
            if data["truncated"]:
                abort(413,description="Покриття: скоротіть період")
            points=data["points"]
            source="current_binding_filtered_fields"
        else:
            device=selected_overview_device_id()
            if device is None:
                return jsonify({"state":"unavailable","reason":"device_missing"}),409
            points=rows("SELECT /*+ MAX_EXECUTION_TIME(2500) */ m.observed_at_utc,m.value_decimal,m.quality "
                        "FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
                        "WHERE m.device_id=%s AND s.signal_key=%s AND m.observed_at_utc BETWEEN %s AND %s "
                        "ORDER BY m.observed_at_utc LIMIT %s",
                        (device,key,start,end,ARCHIVE_COVERAGE_MAX_ROWS+1))
            if len(points)>ARCHIVE_COVERAGE_MAX_ROWS:
                abort(413,description="Покриття: скоротіть період")
            source="stored_signal_samples"
        result=archive_series_coverage(points,start,end,threshold)
        return jsonify(serialize({"state":"available" if points else "empty","data_source":"mysql",
                                  "source":source,"signal_key":key,**result}))
    except (pymysql.MySQLError,ValueError,TypeError,KeyError,ArithmeticError):
        LOGGER.warning("Archive series coverage unavailable")
        return jsonify({"state":"unavailable","reason":"archive_read_or_budget_unavailable"}),503
    finally:
        if db.open:
            db.rollback()


@app.get("/api/v1/archive/gaps")
def archive_gap_report():
    from .archive_integrity import load, MAX_WINDOW
    start,end=checked_utc("start"),checked_utc("end")
    if not start<end<=start+MAX_WINDOW:
        abort(400,description="Діагностика архіву: до 10 хвилин")
    try:
        return jsonify(serialize({"data_source":"mysql",**load(open_db,parallel_registered_devices(),start,end)}))
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
        LOGGER.warning("Archive gap diagnostics unavailable")
        return jsonify({"state":"unavailable","reason":"archive_read_or_budget_unavailable","gaps":[],"batches":[]})


@app.get("/api/v1/parallel/site-rollup")
def parallel_site_rollup():
    from .site_rollup_store import period_report
    from .site_rollup import SCHEMA
    day,period=energy_profile_request()
    db=conn()
    try:
        with db.cursor() as c:
            c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        def query(sql,args=()):
            if not sql.startswith("SELECT "):raise ValueError("Expected SELECT")
            return rows("SELECT /*+ MAX_EXECUTION_TIME(1500) */ "+sql[7:],args)
        report=period_report(query,parallel_registered_devices(),day.date(),period)
        return jsonify(serialize({"data_source":"mysql",**report}))
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
        LOGGER.warning("Persisted site rollup unavailable")
        return jsonify({"state":"unavailable","schema":SCHEMA,"reason":"rollup_unavailable_or_not_provisioned","scenarios":{}})
    finally:
        db.rollback()


@app.get("/api/v1/parallel/site-history")
def parallel_site_history():
    from .site_history import load,csv_rows,MAX_WINDOW,METHOD,data_revision
    from flask import Response
    start,end=checked_utc("start"),checked_utc("end")
    fmt=request.args.get("format","json")
    expected_revision=request.args.get("data_revision")
    if (fmt not in ("json","csv") or not start<end<=start+MAX_WINDOW
            or (expected_revision is not None and (fmt!="csv" or not re.fullmatch("[a-f0-9]{64}",expected_revision)))):
        abort(400,description="Спільна історія: до 25 годин, JSON або CSV")
    try:
        report=load(open_db,parallel_registered_devices(),start,end,use_materialized=True)
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError):
        LOGGER.warning("Site history unavailable")
        return jsonify({"state":"unavailable","method":METHOD,"reason":"archive_read_or_budget_unavailable","scenarios":{}})
    if report.get("scenarios"):
        report["data_revision"]=data_revision(report)
    if fmt=="csv":
        if not report.get("scenarios"):
            return jsonify(serialize(report)),409
        if expected_revision is not None and expected_revision!=report["data_revision"]:
            return jsonify({"state":"revision_changed","reason":"archive_changed_since_graph","data_revision":report["data_revision"]}),409
        return Response(csv_rows(report),mimetype="text/csv",
                        headers={"Content-Disposition":"attachment; filename=rakurs-site-history.csv","Cache-Control":"no-store",
                                 "X-RAKURS-Data-Revision":report["data_revision"]})
    return jsonify(serialize({"data_source":"mysql",**report}))


@app.get("/api/v1/parallel/gen-history")
def parallel_gen_history():
    from .gen_history import load_history, FIELDS, MAX_WINDOW
    key=checked_key()
    start,end=checked_utc("start"),checked_utc("end")
    if key not in FIELDS or not start < end <= start+MAX_WINDOW:
        abort(400,description="GEN: показник та період до 25 годин")
    try:
        report=load_history(open_db,parallel_registered_devices(),key,start,end)
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError,OSError):
        LOGGER.warning("GEN history unavailable")
        report={"state":"unavailable","reason":"archive_read_or_budget_unavailable","devices":[],"buckets":[]}
    return jsonify(serialize({"data_source":"mysql",**report}))


@app.get("/api/v1/parallel/mppt-yield")
def parallel_mppt_yield():
    """Opt-in strict DC power integral; independent of forecast and chart samples."""
    from .energy_net_analytics import load_mppt_yield, MPPT_YIELD_METHOD
    from .pv_profile import load_topology
    day,period=energy_profile_request()
    if period!="day" or day.year<2025:
        abort(400,description="MPPT: питомий виробіток за одну добу від 2025 року")
    buckets=profile_bounds(day,"day")
    base={"data_source":"mysql","date":day.date().isoformat(),"method":MPPT_YIELD_METHOD,
          "estimated":True,"physical_energy_verified":False,"physical_topology_verified":False,
          "counter_energy":False,"forecast_energy":False}
    try:
        topology=load_topology()
        if topology is None:
            return jsonify({**base,"state":"unavailable","reason":"pv_topology_missing","trackers":[]})
        report=load_mppt_yield(open_db,parallel_registered_devices(),topology,buckets[0][0],buckets[-1][1])
        return jsonify(serialize({**base,**report}))
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError,OSError):
        LOGGER.warning("MPPT yield unavailable")
        return jsonify({**base,"state":"unavailable","reason":"archive_read_or_budget_unavailable","trackers":[]})


@app.get("/api/v1/parallel/mppt-history")
def parallel_mppt_history():
    from .mppt_history import load_history, MAX_WINDOW
    from .pv_profile import public_profile
    start, end = checked_utc("start"), checked_utc("end")
    if not start < end <= start + MAX_WINDOW:
        abort(400, description="MPPT: період до 25 годин")
    try:
        topology = public_profile()["topology"]
        if topology.get("state") != "configured":
            return jsonify({"data_source":"mysql","state":"unavailable","reason":"pv_topology_missing","trackers":[],"buckets":[]})
        report = load_history(open_db, parallel_registered_devices(), topology, start, end, archive_signal_evidence)
    except (pymysql.MySQLError, ValueError, TimeoutError, ArithmeticError, KeyError, TypeError, OSError):
        LOGGER.warning("MPPT history unavailable")
        report = {"state":"unavailable","reason":"archive_read_or_budget_unavailable","trackers":[],"buckets":[]}
    return jsonify(serialize({"data_source":"mysql",**report}))


@app.get("/api/v1/parallel/frame")
def parallel_archive_frame():
    """Exact by default; opt-in bounded prior samples retain measured timestamps."""
    at = checked_utc("at")
    mode=request.args.get("mode","exact")
    if mode not in ("exact","prior"):
        abort(400, description="Некоректний режим кадру")
    devices = parallel_registered_devices()
    output = [{"device_key":d["device_key"],"slot_no":d["slot_no"],"values":{}} for d in devices]
    keys = PARALLEL_SIGNAL_KEYS
    mppt_keys = tuple(f"pv{n}_{field}" for n in (1, 2) for field in ("power", "voltage", "current"))
    if request.args.get("group") == "mppt":
        keys = mppt_keys
    elif request.args.get("group") == "overview":
        keys = (*keys, *mppt_keys, *GEN_OVERVIEW_KEYS, *OVERVIEW_GRID_KEYS)
    if devices:
        ids = tuple(d["id"] for d in devices)
        if mode=="prior":
            # Each branch is an independent bounded index lookup. Avoid the
            # correlated scalar subquery: production MySQL returned an older
            # row despite an exact sample at the cursor. One round trip, at
            # most 2 x len(keys) results, no window scan or interpolation.
            keys=tuple(dict.fromkeys(keys))
            catalog=rows("SELECT id,signal_key FROM rakurs_signals WHERE signal_key IN ("+
                         ",".join(["%s"]*len(keys))+")",keys)
            lookup={r["signal_key"]:r["id"] for r in catalog}
            pairs=[(device_id,lookup[key]) for device_id in ids for key in keys if key in lookup]
            # Numeric PK seeks, as in parallel_latest_batch. Resolve the
            # latest row first, including NULL/bad quality, then annotate
            # its original evidence. Never search backwards for a good row.
            branch_sql=(
                "(SELECT x.device_id,x.signal_id,x.value_decimal,x.quality,"
                "x.observed_at_utc,x.ingest_source FROM rakurs_samples x "
                "FORCE INDEX (PRIMARY) WHERE x.device_id=%s AND x.signal_id=%s "
                "AND x.observed_at_utc BETWEEN %s AND %s "
                "ORDER BY x.observed_at_utc DESC LIMIT 1)")
            lower=at-timedelta(seconds=90)
            params=tuple(v for device_id,signal_id in pairs for v in (device_id,signal_id,lower,at))
            cursor_sql=("SELECT x.*,s.signal_key,s.unit FROM ("+
                        " UNION ALL ".join(branch_sql for _ in pairs)+
                        ") AS x STRAIGHT_JOIN rakurs_signals s ON s.id=x.signal_id")
            samples=rows(archive_signal_evidence(cursor_sql),params) if pairs else []
        else:
            samples = rows(
            archive_signal_evidence("SELECT m.device_id,s.id AS signal_id,s.signal_key,s.unit,m.value_decimal,m.quality,m.observed_at_utc,m.ingest_source "
            "FROM rakurs_samples AS m JOIN rakurs_signals AS s ON s.id=m.signal_id "
            "WHERE m.device_id IN ("+",".join(["%s"]*len(ids))+") "
            "AND m.observed_at_utc=%s AND s.signal_key IN ("+
            ",".join(["%s"]*len(keys))+")"),
            ids+(at,)+keys)
        by_id = {d["id"]:item for d,item in zip(devices,output)}
        for sample in samples:
            item = by_id.get(sample["device_id"])
            if item is not None:
                if mode=="prior":
                    stamp=sample["observed_at_utc"]
                    if not isinstance(stamp,datetime) or not at-timedelta(seconds=90)<=stamp<=at:
                        continue
                    sample["cursor_lag_us"]=(at-stamp)//timedelta(microseconds=1)
                sample.pop("signal_id",None)
                item["values"][sample["signal_key"]] = sample
    if request.args.get("group") == "overview":
        from .gen_history import archive_frame, FIELDS
        # Do not fall back to unverified signal rows for GEN, including
        # field-only channels with no registered signal ID.
        for item in output:
            for key in FIELDS:
                item["values"].pop(key,None)
        try:
            reports=archive_frame(rows,devices,at,mode)
            for item in output:
                item["values"].update(reports.get(item["slot_no"],{}))
        except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,KeyError,TypeError,OSError):
            LOGGER.warning("GEN archive frame unavailable")
    return jsonify(serialize({"data_source":"mysql","at":at,"devices":output,
                              "aggregate_verified":False,"frame_mode":mode}))


# Read-only live projection of commissioned physical fields. No synthetic archive
# rows and no assumption that external CT reports are independent site totals.
LIVE_FIELD_REPORTS={
    "p3_0211":("load_power","Навантаження · звіт","W","кВт"),
    "p3_0179":("grid_power","Зовнішні CT · звіт","W","кВт"),
    "p3_0156":("battery_power","АКБ · звіт","W","кВт"),
    "p3_0160":("battery_current","Струм АКБ · звіт","A","А"),
    "p3_0154":("battery_voltage","Напруга АКБ · звіт інвертора","V","В"),
    "p3_0153":("battery_temperature","Температура АКБ · звіт інвертора","°C","°C"),
    "p3_0113":("bms_charge_voltage","Напруга заряджання BMS","V","В"),
    "p3_0115":("bms_charge_current","Струм заряджання BMS · ліміт","A","А"),
    "p3_0116":("bms_discharge_current","Струм розряджання BMS · ліміт","A","А"),
    "p3_0117":("bms_soc","SOC BMS","%","%"),
    "p3_0118":("bms_voltage","Напруга BMS","V","В"),
    "p3_0119":("bms_current","Струм BMS · останній прийнятий звіт","A","А"),
    "p3_0120":("bms_max_charge_current","Максимальний струм заряджання BMS","A","А"),
    "p3_0121":("bms_max_discharge_current","Максимальний струм розряджання BMS","A","А"),
    "v1053_0217":("bms_temperature","Температура BMS","°C","°C"),
    "v1053_0512":("generator_total_hours","Загальне напрацювання генератора","h","год"),
    "v1053_0539":("generator_day_hours","Добове напрацювання генератора","h","год"),
}


GEN_FIELD_REPORTS={
    "p3_0216":("generator_l1_power","GEN L1 · звіт","W","кВт"),
    "p3_0217":("generator_l2_power","GEN L2 · звіт","W","кВт"),
    "p3_0218":("generator_l3_power","GEN L3 · звіт","W","кВт"),
    "p3_0219":("generator_power","GEN · звіт","W","кВт"),
    "p3_0150":("generator_status","Стан GEN · біт звіту",None,"біт"),
}


def physical_field_reports(devices, include_generator=False):
    definitions={**LIVE_FIELD_REPORTS,**GEN_FIELD_REPORTS} if include_generator else LIVE_FIELD_REPORTS
    ids=tuple(dict.fromkeys(d["id"] for d in devices if d.get("member_verified")==1 and d.get("transport_verified")==1 and d.get("kind")=="inverter"))
    if not ids:
        return []
    # Check the existing enabled binding PK before touching sample history.
    # Uncommissioned fields cannot pass the outer evidence predicate, so
    # skip those seeks entirely (including long histories of retired fields).
    # For commissioned fields choose the latest good decoder row BEFORE
    # testing its revision/evidence; never search back for a passing row.
    # Site operator confirmed CAN BMS is connected only to physical slot 1.
    # Never project secondary BMS rows or duplicate shared battery reports.
    primary={d["id"] for d in devices if d["id"] in ids and d.get("slot_no")==1
             and d.get("device_key")=="deye_inverter_1"}
    primary_keys={d["device_key"] for d in devices if d["id"] in primary}
    pairs=[(did,key) for did in ids for key,definition in definitions.items()
           if not definition[0].startswith("bms_") or did in primary]
    # Resolve the small catalog first: MySQL can use literal numeric
    # primary-key prefixes for each descending seek without a joined sort.
    # The production A/B read gave identical rows with this access path.
    keys=tuple(dict.fromkeys(key for _,key in pairs))
    bindings=rows(
        "SELECT f.id,f.field_key,b.device_id FROM rakurs_modbus_fields f "
        "JOIN rakurs_decoder_bindings b ON b.field_id=f.id AND b.enabled=1 "
        "WHERE f.field_key IN ("+",".join(["%s"]*len(keys))+") "
        "AND b.device_id IN ("+",".join(["%s"]*len(ids))+")", keys+ids)
    lookup={}
    wanted=set(pairs)
    for row in bindings:
        key=(row["device_id"],row["field_key"])
        if key not in wanted:
            continue
        if key in lookup:
            raise ValueError("Ambiguous active field binding")
        lookup[key]=row["id"]
    pairs=[(did,lookup[(did,key)]) for did,key in pairs if (did,key) in lookup]
    if not pairs:
        return []
    branch=("SELECT * FROM (SELECT x.device_id,x.field_id,x.value_decimal,x.quality,"
            "x.observed_at_utc,x.ingest_source FROM rakurs_modbus_field_samples x "
            "FORCE INDEX (PRIMARY) WHERE x.device_id=%s AND x.field_id=%s "
            "AND x.quality='good' AND x.ingest_source='rakurs_verified_decoder' "
            "ORDER BY x.observed_at_utc DESC LIMIT 1) AS latest_field")
    reports=rows(
        "SELECT d.device_key,f.field_key,f.unit,m.value_decimal,m.quality,m.observed_at_utc,m.ingest_source "
        "FROM ("+" UNION ALL ".join(branch for _ in pairs)+") AS m "
        "STRAIGHT_JOIN rakurs_devices d ON d.id=m.device_id "
        "STRAIGHT_JOIN rakurs_modbus_fields f ON f.id=m.field_id "
        "STRAIGHT_JOIN rakurs_parallel_members pm ON pm.device_id=d.id AND pm.member_kind='physical' "
        "AND pm.member_verified=1 AND pm.transport_verified=1 "
        "STRAIGHT_JOIN rakurs_decoder_bindings b ON b.device_id=d.id AND b.field_id=f.id "
        "AND b.enabled=1 AND b.serial_number=d.serial_number "
        "STRAIGHT_JOIN rakurs_decoded_evidence e ON e.device_id=m.device_id AND e.field_id=m.field_id "
        "AND e.observed_at_utc=m.observed_at_utc AND (e.mapping_revision=b.mapping_revision OR COALESCE(JSON_CONTAINS(b.identity_variants_json,JSON_OBJECT('base_revision',b.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1) "
        "AND e.signal_id <=> b.signal_id "
        "STRAIGHT_JOIN rakurs_modbus_frames rf ON rf.id=e.frame_id AND rf.poll_id=e.poll_id "
        "AND rf.device_id=e.device_id AND rf.captured_at_utc=e.observed_at_utc "
        "AND rf.status='ok' AND rf.function_code=b.function_code AND rf.function_code IN (3,4) "
        "AND rf.start_address<=b.start_address "
        "AND b.start_address+COALESCE(CAST(JSON_UNQUOTE(JSON_EXTRACT(b.rule_json,'$.word_offsets[last]')) AS UNSIGNED)+1,b.word_count) "
        "<=rf.start_address+rf.requested_count "
        "STRAIGHT_JOIN rakurs_modbus_poll_runs rp ON rp.id=rf.poll_id AND rp.device_id=rf.device_id "
        "AND rp.slave_id=pm.modbus_address AND rp.transport IN ('gateway','modbus-tcp') "
        "AND rp.status='complete' AND rp.quality='good' AND rp.request_count=rp.response_count "
        "AND rp.response_count>0 AND rp.exception_count=0 "
        "AND rp.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
        "STRAIGHT_JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=rp.id "
        "AND rf.captured_at_utc<=UTC_TIMESTAMP(6) "
        "WHERE d.kind='inverter' AND m.quality='good' AND m.ingest_source='rakurs_verified_decoder'",
        tuple(v for pair in pairs for v in pair))
    result=[]
    for item in reports:
        key,label,source_unit,target_unit=definitions[item["field_key"]]
        value=item["value_decimal"]
        if item["unit"]!=source_unit or value is None or not Decimal(str(value)).is_finite():
            continue
        number=Decimal(str(value))
        if key=="generator_status" and number not in (0,1):
            continue
        is_bms=key.startswith("bms_")
        if is_bms and item["device_key"] not in primary_keys:
            continue
        if key=="bms_current" and (number in (0,-1) or abs(number)>1000 or number!=number.to_integral_value()):
            continue
        result.append(dict(item,signal_key=key,label_uk=label,unit=target_unit,
                           value_decimal=number/(1000 if source_unit=="W" else 1),
                           report_only=True,sign_verified=False,
                           **({"source_slot":1,"source_scope":"shared_bms",
                               "aggregation_verified":False,
                               "last_accepted_report":True} if is_bms else {})))
    return result


GEN_OVERVIEW_KEYS = ("generator_power", "generator_l1_voltage", "generator_l2_voltage", "generator_l3_voltage",
                     "generator_l1_power", "generator_l2_power", "generator_l3_power",
                     "generator_energy_today", "generator_energy_total")


def parallel_latest_batch(devices, include_mppt=False, include_generator=False):
    """Bounded constant-key latest seeks, followed by current evidence checks.

    Latest NULL, bad quality and legacy rows are not replaced by older
    samples. Resolve the catalog once, then use numeric PK seeks.
    """
    if not devices:
        return []
    ids=tuple(dict.fromkeys(d["id"] for d in devices))
    keys = (*PARALLEL_SIGNAL_KEYS, *(f"pv{n}_{field}" for n in (1, 2) for field in ("power", "voltage", "current"))) if include_mppt else PARALLEL_SIGNAL_KEYS
    if include_generator:
        keys = (*keys, *GEN_OVERVIEW_KEYS)
    # The operational overview requests MPPT and GEN together. Include
    # grid voltage/frequency in that opt-in profile, with existing evidence
    # and freshness checks; leave the default parallel API scope unchanged.
    if include_mppt and include_generator:
        keys = (*keys, *OVERVIEW_GRID_KEYS)
    keys=tuple(dict.fromkeys(keys))
    catalog=rows("SELECT id,signal_key FROM rakurs_signals WHERE signal_key IN ("+
                 ",".join(["%s"]*len(keys))+")",keys)
    lookup={r["signal_key"]:r["id"] for r in catalog}
    pairs=[(did,lookup[key]) for did in ids for key in keys if key in lookup]
    branch=("SELECT * FROM (SELECT mx.device_id,mx.signal_id,mx.value_decimal,mx.quality,"
            "mx.observed_at_utc,mx.ingest_source FROM rakurs_samples AS mx "
            "FORCE INDEX (PRIMARY) WHERE mx.device_id=%s AND mx.signal_id=%s "
            "ORDER BY mx.observed_at_utc DESC LIMIT 1) AS latest_signal")
    signals=rows(
        "SELECT s.signal_key,s.label_uk,s.unit,m.value_decimal,m.quality,"
        "m.observed_at_utc,d.device_key,m.ingest_source "
        "FROM ("+" UNION ALL ".join(branch for _ in pairs)+") AS m "
        "STRAIGHT_JOIN rakurs_signals s ON s.id=m.signal_id "
        "STRAIGHT_JOIN rakurs_devices d ON d.id=m.device_id "
        "WHERE 1=1 "
        "AND (NOT (m.ingest_source <=> 'rakurs_verified_decoder') OR EXISTS ("
        "SELECT 1 FROM rakurs_decoder_bindings b FORCE INDEX (uq_decoder_signal) "
        "STRAIGHT_JOIN rakurs_parallel_members pm ON pm.device_id=b.device_id "
        "AND pm.member_kind='physical' AND pm.member_verified=1 AND pm.transport_verified=1 "
        "STRAIGHT_JOIN rakurs_decoded_evidence e ON e.device_id=b.device_id AND e.field_id=b.field_id "
        "AND e.signal_id=s.id AND (e.mapping_revision=b.mapping_revision OR COALESCE(JSON_CONTAINS(b.identity_variants_json,JSON_OBJECT('base_revision',b.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1) AND e.observed_at_utc=m.observed_at_utc "
        "STRAIGHT_JOIN rakurs_modbus_field_samples fs ON fs.device_id=e.device_id AND fs.field_id=e.field_id "
        "AND fs.observed_at_utc=e.observed_at_utc AND fs.quality='good' "
        "AND fs.ingest_source='rakurs_verified_decoder' AND fs.value_decimal IS NOT NULL "
        "STRAIGHT_JOIN rakurs_modbus_frames rf ON rf.id=e.frame_id AND rf.poll_id=e.poll_id "
        "AND rf.device_id=e.device_id AND rf.captured_at_utc=e.observed_at_utc "
        "AND rf.status='ok' AND rf.function_code=b.function_code AND rf.function_code IN (3,4) "
        "AND rf.start_address<=b.start_address "
        "AND b.start_address+COALESCE(CAST(JSON_UNQUOTE(JSON_EXTRACT(b.rule_json,'$.word_offsets[last]')) AS UNSIGNED)+1,b.word_count) "
        "<=rf.start_address+rf.requested_count "
        "STRAIGHT_JOIN rakurs_modbus_poll_runs rp ON rp.id=rf.poll_id AND rp.device_id=rf.device_id "
        "AND rp.slave_id=pm.modbus_address AND rp.transport IN ('gateway','modbus-tcp') "
        "AND rp.status='complete' AND rp.quality='good' AND rp.request_count=rp.response_count "
        "AND rp.response_count>0 AND rp.exception_count=0 "
        "AND rp.ingest_source IN ('rakurs_full_scan','rakurs_poll_worker') "
        "STRAIGHT_JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=rp.id "
        "AND rf.captured_at_utc<=UTC_TIMESTAMP(6) "
        "WHERE b.device_id=d.id AND b.signal_id=s.id AND b.enabled=1 "
        "AND b.serial_number=d.serial_number AND d.kind='inverter')) "
        "ORDER BY d.id,s.signal_key",
        tuple(v for pair in pairs for v in pair)) if pairs else []
    # Physical report projections take precedence over old imported signal rows.
    reports=physical_field_reports(devices, include_generator=True) if include_generator else physical_field_reports(devices)
    # A commissioned native grid total takes precedence over the external CT
    # fallback. All shared-node values remain device reports.
    direct_grid={(r["device_key"],r["signal_key"]) for r in signals if r["signal_key"]=="grid_power"
                 and r.get("quality")=="good" and r.get("value_decimal") is not None
                 and r.get("ingest_source")=="rakurs_verified_decoder"}
    reports=[r for r in reports if (r["device_key"],r["signal_key"]) not in direct_grid]
    for r in signals:
        if r["signal_key"] in ("load_power","battery_power","grid_power","battery_current") and r.get("ingest_source")=="rakurs_verified_decoder":
            r["report_only"]=True
            r["sign_verified"]=False
    projected={(r["device_key"],r["signal_key"]) for r in reports}
    # No imported or independently selected BMS signal may fill a missing
    # commissioned shared-BMS report, in particular on the secondary slot.
    return reports+[r for r in signals if (r["device_key"],r["signal_key"]) not in projected
                    and not r["signal_key"].startswith("bms_")]


@app.get("/api/v1/parallel/snapshot")
def parallel_snapshot():
    devices = parallel_registered_devices()
    output = describe_topology(devices)["devices"]
    by_key = {d["device_key"]:dict(d, values={}, telemetry_error=False) for d in output}
    # Registry membership is resolved fresh. Snapshot caching is opt-in;
    # cache unannotated rows and recalculate freshness on every response.
    snapshot_key = ("parallel_snapshot", tuple((d["id"], d["device_key"]) for d in devices))
    include_mppt = request.args.get("mppt") == "1"
    include_generator = request.args.get("generator") == "1"
    options = {**({"include_mppt": True} if include_mppt else {}), **({"include_generator": True} if include_generator else {})}
    if options:
        snapshot_key = (*snapshot_key, tuple(options))
    samples = timed_stage("snapshot_latest",cached_read,snapshot_key,
                          read_cache_ttl("RAKURS_SNAPSHOT_CACHE_SECONDS", 0),
                          lambda: parallel_latest_batch(devices, **options))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for sample in samples:
        device = by_key.get(sample["device_key"])
        if device is None:
            continue
        annotate_freshness(sample, now)
        device["values"].setdefault(sample["signal_key"], sample)
    response={"data_source":"mysql","snapshot_api":1,
              "devices":list(by_key.values()),"aggregation_verified":False}
    # Opt-in on the existing authenticated endpoint, so existing consumers
    # and independent latest readings are not changed by this release.
    if request.args.get("paired")=="1":
        from .paired_snapshot import load_live_paired_snapshot, apply_coherent_core, unavailable
        include_site=request.args.get("site")=="1"
        try:
            response["paired_snapshot"]=timed_stage("snapshot_pair",load_live_paired_snapshot,
                rows,devices,**({"site_fields":True} if include_site else {}))
        except pymysql.MySQLError:
            LOGGER.warning("Paired snapshot read unavailable")
            response["paired_snapshot"]=unavailable("database_read_unavailable")
        apply_coherent_core(response["devices"], response["paired_snapshot"],
                            annotate_freshness, datetime.now(timezone.utc).replace(tzinfo=None))
        if include_site:
            from .site_measurement import build
            from .pv_profile import load_topology
            try:
                topology=load_topology()
            except (OSError,ValueError,TypeError,KeyError):
                topology=None
            response["site_measurement"]=timed_stage("snapshot_site",build,response["paired_snapshot"],topology)
            from .archive_integrity import grid_observation
            for device in response["site_measurement"].get("devices",[]):
                device["grid_observation"] = grid_observation(device)
    return jsonify(serialize(response))


def annotate_freshness(sample, now_utc):
    if sample.get("ingest_source")=="rakurs_verified_decoder" and sample.get("quality")=="good":
        sample["register_verified"]=True
    stamp = sample.get("observed_at_utc")
    if isinstance(stamp, datetime):
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone(timezone.utc).replace(tzinfo=None)
        age = (now_utc - stamp).total_seconds()
        sample["age_seconds"] = max(0, int(age))
        sample["freshness_state"] = ("invalid_time" if age < -60 else
            "online" if age <= 120 else "warning" if age <= 600 else "offline")
    else:
        sample["age_seconds"] = None
        sample["freshness_state"] = "unknown"


@app.get("/api/v1/parallel/latest")
def parallel_device_latest():
    selected = parallel_selected_device()
    options = {**({"include_mppt": True} if request.args.get("mppt")=="1" else {}), **({"include_generator": True} if request.args.get("generator")=="1" else {})}
    samples = parallel_latest_batch([selected], **options)
    latest = {}
    for sample in samples:
        latest.setdefault(sample["signal_key"], sample)
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    for sample in latest.values():
        annotate_freshness(sample, now_utc)
    return jsonify({
        "data_source": "mysql", 
        "device_key": selected["device_key"],
        "values": serialize(latest),
        "total_values": None,
        "shared_battery_soc": None,
        "aggregation_verified": False,
    })


@app.get("/api/v1/parallel/events")
def parallel_device_events():
    selected = parallel_selected_device()
    entries = rows(
        "SELECT e.observed_at_utc, e.severity, e.event_code, e.message, "
        "e.source, d.device_key "
        "FROM rakurs_device_events AS e "
        "JOIN rakurs_devices AS d ON d.id=e.device_id "
        "WHERE e.device_id=%s ORDER BY e.observed_at_utc DESC LIMIT 50",
        (selected["id"],),
    )
    return jsonify({
        "data_source": "mysql", "device_key": selected["device_key"],
        "events": serialize(entries),
    })


@app.get("/api/v1/parallel/history")
def parallel_device_history():
    selected = parallel_selected_device()
    key = checked_key()
    if key not in PARALLEL_SIGNAL_KEYS and key not in FIELD_HISTORY_KEYS:
        abort(400, description="Непідтверджений сигнал профілю")
    try:
        hours = int(request.args.get("hours", "24"))
    except ValueError:
        abort(400, description="Некоректний проміжок часу")
    if not 1 <= hours <= 168:
        abort(400, description="Доступно 1–168 годин")
    anchor = request.args.get("anchor","now")
    if anchor not in {"now","latest"}:
        abort(400,description="Некоректний період")
    if key in FIELD_HISTORY_KEYS:
        end=device_archive_end(selected["id"]) if anchor=="latest" else datetime.now(timezone.utc).replace(tzinfo=None)
        return jsonify({"data_source":"mysql","hours":hours,
                        **field_history_payload(selected,key,end-timedelta(hours=hours) if end else None,end,
                                                auto=request.args.get("resolution")=="auto")})
    if request.args.get("resolution") == "auto":
        end = device_archive_end(selected["id"]) if anchor == "latest" else datetime.now(timezone.utc).replace(tzinfo=None)
        return jsonify({"data_source":"mysql","device_key":selected["device_key"],"signal_key":key,
                        "hours":hours,"aggregation_verified":False,
                        **chart_payload(selected["id"],key,end-timedelta(hours=hours) if end else None,end)})
    cutoff = "%s" if anchor == "latest" else "UTC_TIMESTAMP(6)"
    end = device_archive_end(selected["id"]) if anchor == "latest" else None
    cutoff_args = (end,) if anchor == "latest" else ()
    data = rows(
        "SELECT m.observed_at_utc, m.value_decimal, m.quality, s.unit, m.ingest_source "
        "FROM rakurs_samples AS m "
        "JOIN rakurs_signals AS s ON s.id=m.signal_id "
        "WHERE m.device_id=%s AND s.signal_key=%s "
        ""
        "AND m.observed_at_utc >= " + cutoff + " - INTERVAL %s HOUR "
        "ORDER BY m.observed_at_utc DESC LIMIT %s",
        (selected["id"], key) + cutoff_args + (hours, MAX_HISTORY + 1),
    )
    truncated = len(data) > MAX_HISTORY
    points = data[:MAX_HISTORY]
    points.reverse()
    return jsonify({
        "data_source": "mysql", "device_key": selected["device_key"],
        "signal_key": key, "hours": hours,
        "points": serialize(points), "truncated": truncated,
        "aggregation_verified": False,
    })


POLL_UID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def parallel_live_poll():
    selected = parallel_selected_device()
    poll_uid = request.args.get("poll_uid", "")
    if poll_uid and not POLL_UID_RE.fullmatch(poll_uid):
        abort(400, description="Некоректний ідентифікатор опитування")
    where = "AND poll_uid=%s " if poll_uid else ""
    params = ((selected["id"], poll_uid) if poll_uid else (selected["id"],))
    poll = one(
        "SELECT id,poll_uid,observed_at_utc,status,quality,request_count,"
        "response_count,exception_count FROM rakurs_modbus_poll_runs "
        "WHERE device_id=%s " + where +
        "ORDER BY observed_at_utc DESC,id DESC LIMIT 1", params,
    )
    return selected, poll


def parallel_page_options(max_limit):
    try:
        offset = int(request.args.get("offset", "0"))
        limit = int(request.args.get("limit", "100"))
    except ValueError:
        abort(400, description="Некоректні параметри сторінки")
    if not 0 <= offset <= 100000 or not 1 <= limit <= max_limit:
        abort(400, description="Некоректний діапазон сторінки")
    return offset, limit


def raw_capture_health(device, last):
    """Evidence of archived wire reads, never a live telemetry assertion.

    Inspect only the latest poll for the slot, then exact versioned group
    UIDs from that same cycle. Do not combine independent cycles.
    """
    result = {"state":"not_observed","cycle_id":None,
              "expected_groups":None,"archived_groups":0,"successful_groups":0,
              "missing_groups":[], "telemetry_verified":False}
    if (not last or last.get("ingest_source")!="rakurs_poll_worker"
            or last.get("transport") not in ("modbus-tcp","gateway")
            or last.get("slave_id") is None
            or not device.get("member_verified") or not device.get("transport_verified")
            or device.get("modbus_address")!=last.get("slave_id")):
        return result
    import re
    from .register_decoder import plan_candidate_reads
    uid=last.get("poll_uid") or ""
    match=re.fullmatch(r"(v64g_[0-9a-f]{32})_([0-9]{2})",uid)
    if not match:
        good=(last.get("status")=="complete" and last.get("quality")=="good"
              and last.get("request_count")==last.get("response_count")==1
              and last.get("exception_count")==0)
        result.update(state="probe_success" if good else "probe_unsuccessful",
                      archived_groups=1,successful_groups=int(good))
        return result
    plan=plan_candidate_reads()["requests"]
    expected={f"{match[1]}_{i:02d}":g for i,g in enumerate(plan,1)}
    if uid not in expected:
        result["state"]="invalid_cycle"
        return result
    captures=rows(
        "SELECT p.poll_uid,p.status AS poll_status,p.quality,p.transport,p.slave_id,"
        "p.request_count,p.response_count,p.exception_count,"
        "f.function_code,f.start_address,f.requested_count,f.status AS frame_status "
        "FROM rakurs_modbus_poll_runs p JOIN rakurs_modbus_frames f ON "
        "f.poll_id=p.id AND f.device_id=p.device_id "
        "WHERE p.device_id=%s AND p.ingest_source=%s AND p.poll_uid IN ("+
        ",".join(["%s"]*len(expected))+") LIMIT %s",
        (device["id"],"rakurs_poll_worker",*expected,len(expected)+1))
    found=set()
    successful=set()
    invalid=False
    for row in captures:
        key=row.get("poll_uid")
        group=expected.get(key)
        if (group is None or key in found
                or row.get("transport")!=last["transport"]
                or row.get("slave_id")!=last["slave_id"]
                or row.get("request_count")!=1
                or any(row.get(k)!=group[k] for k in ("function_code","start_address"))
                or row.get("requested_count")!=group["register_count"]):
            invalid=True
            continue
        found.add(key)
        if (row.get("poll_status")=="complete" and row.get("quality")=="good"
                and row.get("frame_status")=="ok" and row.get("response_count")==1
                and row.get("exception_count")==0):
            successful.add(key)
    state=("invalid_cycle" if invalid else
           "cycle_complete" if len(successful)==len(expected) else "cycle_partial")
    result.update(state=state,cycle_id=match[1],expected_groups=len(expected),
                  archived_groups=len(found),successful_groups=len(successful),
                  missing_groups=[i for i,key in enumerate(expected,1) if key not in found])
    return result


def latest_physical_read(device, now):
    """Recent archived attempt from either commissioned source; never a process-health claim.

    Keep the historical V64 candidate-review contract separate. A failed latest
    attempt must not be replaced by an older successful one.
    """
    result = {"state":"not_observed","last_poll":None,"age_seconds":None,
              "freshness_state":"no_data"}
    if not (device.get("member_verified") and device.get("transport_verified")
            and device.get("modbus_address") is not None):
        return result
    last = one(
        "SELECT /*+ MAX_EXECUTION_TIME(700) */ p.id AS poll_id,p.observed_at_utc,"
        "p.finished_at_utc,p.status,p.quality,p.response_count,p.exception_count,"
        "p.transport,p.slave_id,p.poll_uid,p.ingest_source,p.request_count,"
        "fp.poll_id AS fingerprint_poll_id FROM rakurs_modbus_poll_runs p "
        "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id "
        "WHERE p.device_id=%s AND p.slave_id=%s "
        "AND p.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
        "AND p.transport IN ('gateway','modbus-tcp') AND p.observed_at_utc >= %s "
        "ORDER BY p.observed_at_utc DESC,p.id DESC LIMIT 1",
        (device["id"],device["modbus_address"],now-timedelta(minutes=10)))
    if not last:
        return result
    stamp=last.get("observed_at_utc")
    age=None
    if isinstance(stamp,datetime):
        if stamp.tzinfo is not None:
            stamp=stamp.astimezone(timezone.utc).replace(tzinfo=None)
        age=(now-stamp).total_seconds()
    good=(last.get("status")=="complete" and last.get("quality")=="good"
          and last.get("request_count")==last.get("response_count")
          and (last.get("response_count") or 0)>0 and last.get("exception_count")==0)
    state=("archive_unverified" if not last.get("fingerprint_poll_id") else
           "archived_read_success" if good else "archived_read_failed")
    freshness=("no_data" if age is None else "invalid_time" if age<0 else
               "recent" if age<=120 else "delayed" if age<=600 else "stale")
    return {"state":state,"last_poll":serialize(last),
            "age_seconds":int(age) if age is not None and age>=0 else None,
            "freshness_state":freshness}


@app.get("/api/v1/parallel/health")
def parallel_live_health():
    """Observation-only health: no connection/collector activity is inferred.

    A recent poll is evidence of archived communication, NOT proof that a
    continuously running collector process is healthy.
    """
    devices = parallel_registered_devices()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    entries = []
    for device in devices:
        last = one(
            "SELECT observed_at_utc,finished_at_utc,status,quality,"
            "response_count,exception_count,transport,slave_id,poll_uid,ingest_source,request_count "
            "FROM rakurs_modbus_poll_runs "
            "WHERE device_id=%s AND ingest_source='rakurs_poll_worker' "
            "ORDER BY observed_at_utc DESC,id DESC LIMIT 1",
            (device["id"],),
        )
        age = None
        freshness = "no_data"
        if last and isinstance(last.get("observed_at_utc"), datetime):
            observed = last["observed_at_utc"]
            if observed.tzinfo is not None:
                observed = observed.astimezone(timezone.utc).replace(tzinfo=None)
            age = (now - observed).total_seconds()
            freshness = ("invalid_time" if age < -60 else
                         "recent" if age <= 120 else
                         "delayed" if age <= 600 else "stale")
        entries.append({
            "device_key": device["device_key"],
            "slot_no": device.get("slot_no"),
            "member_verified": bool(device.get("member_verified")),
            "transport_verified": bool(device.get("transport_verified")),
            "age_seconds": max(0, int(age)) if age is not None else None,
            "freshness_state": freshness,
            "last_poll": serialize(last),
            "raw_capture": raw_capture_health(device,last),
            "physical_read": latest_physical_read(device,now),
            "collector_process_confirmed": False,
        })
    return jsonify({
        "data_source": "mysql", "expected_inverters": 2,
         "collector_process_confirmed": False,
        "devices": entries, "shared_battery_soc_verified": False,
        "warning": "Recent polls do not confirm collector process health; "
                   "no physical Master/Slave or BMS source is inferred.",
    })


def archived_candidate_review(device, cycle_id):
    """Reconstruct an exact V64 cycle from MySQL and verify saved fingerprints."""
    from .register_decoder import candidate_cycle_review, plan_candidate_reads
    from .modbus_archive import normalize, payload_fingerprint
    if not re.fullmatch(r"v64g_[0-9a-f]{32}", cycle_id):
        raise ValueError("Invalid capture cycle")
    if not device.get("member_verified") or not device.get("transport_verified"):
        raise ValueError("Unverified device membership")
    plan=plan_candidate_reads()["requests"]
    uids=tuple(f"{cycle_id}_{i:02d}" for i in range(1,len(plan)+1))
    captures=rows(
        "SELECT p.id AS poll_id,p.poll_uid,p.observed_at_utc,p.transport,"
        "p.slave_id,p.quality,p.ingest_source,p.request_count,"
        "f.id AS frame_id,f.sequence_no,f.captured_at_utc,f.function_code,"
        "f.start_address,f.requested_count,f.status,f.exception_code,f.error_code,"
        "HEX(f.request_bytes) AS request_hex,HEX(f.response_bytes) AS response_hex,"
        "h.payload_sha256 "
        "FROM rakurs_modbus_poll_runs p JOIN rakurs_modbus_frames f "
        "ON f.poll_id=p.id AND f.device_id=p.device_id "
        "JOIN rakurs_modbus_poll_fingerprints h ON h.poll_id=p.id "
        "WHERE p.device_id=%s AND p.poll_uid IN ("+
        ",".join(["%s"]*len(uids))+") ORDER BY p.poll_uid,f.sequence_no LIMIT %s",
        (device["id"],*uids,len(plan)+1))
    if not captures:
        return None
    if len(captures)>len(plan) or len({r["poll_uid"] for r in captures})!=len(captures):
        raise ValueError("Unexpected capture frame count")
    ids=tuple(r["frame_id"] for r in captures)
    raw=rows(
        "SELECT frame_id,poll_id,register_address,raw_uint16,function_code "
        "FROM rakurs_modbus_register_samples WHERE device_id=%s AND frame_id IN ("+
        ",".join(["%s"]*len(ids))+") ORDER BY frame_id,register_address LIMIT %s",
        (device["id"],*ids,8*len(ids)+1))
    if len(raw)>8*len(ids):
        raise ValueError("Unexpected raw register count")
    by_frame={frame_id:[] for frame_id in ids}
    for row in raw:
        by_frame[row["frame_id"]].append(row)
    polls=[]
    for r in captures:
        if (r["request_count"]!=1 or r["slave_id"]!=device.get("modbus_address")
                or r["transport"] not in ("gateway","modbus-tcp")):
            raise ValueError("Unexpected capture identity")
        words=by_frame[r["frame_id"]]
        if any(w["poll_id"]!=r["poll_id"] or w["function_code"]!=r["function_code"]
               or w["register_address"]!=r["start_address"]+i
               for i,w in enumerate(words)):
            raise ValueError("Raw archive register mismatch")
        frame={k:r[k] for k in ("sequence_no","function_code","start_address",
               "requested_count","status","exception_code","error_code","request_hex","response_hex")}
        frame.update(captured_at_utc=serialize(r["captured_at_utc"]),
                     words=[w["raw_uint16"] for w in words],bits=[])
        payload={k:r[k] for k in ("poll_uid","transport","slave_id","quality","ingest_source")}
        payload.update(device_key=device["device_key"],
                       observed_at_utc=serialize(r["observed_at_utc"]),
                       wire_format="rtu" if r["transport"]=="gateway" else None,
                       frames=[frame])
        if payload_fingerprint(normalize(payload))!=r["payload_sha256"]:
            raise ValueError("Archived capture fingerprint mismatch")
        polls.append(payload)
    return candidate_cycle_review(polls)


@app.get("/api/v1/parallel/candidate-review")
def parallel_candidate_review():
    selected=parallel_selected_device()
    cycle_id=request.args.get("cycle_id","")
    try:
        result=archived_candidate_review(selected,cycle_id)
    except ValueError:
        abort(400,description="Некоректний або непідтверджений цикл Modbus")
    return jsonify(serialize(result or {"capture_state":"not_found",
                    "profile_verified":False,"live_ingest_allowed":False,"database_writes":0}))


@app.get("/api/v1/parallel/wide-review")
def parallel_wide_review():
    """Authenticated read-only archive evidence; never a live reading.

    Match the existing raw register and frame readers. Both established
    account roles may inspect the commissioned pair; no control permission
    is granted. Unknown or absent roles fail closed before any evidence read.
    """
    if (g.get("rakurs_user") or {}).get("role") not in ("viewer","admin"):
        abort(403,description="Інженерний перегляд потребує авторизованого доступу")
    from .paired_snapshot import wide_cycle_report,WIDE_REVIEW_UID
    cycle=request.args.get("cycle")
    if (len(request.args.getlist("cycle"))>1 or
            set(request.args)-{"cycle"} or
            (cycle is not None and not WIDE_REVIEW_UID.fullmatch(cycle))):
        abort(400,description="Некоректний ідентифікатор завершеного циклу")
    import sys
    try:
        result=timed_stage("wide_review",wide_cycle_report,sys.modules[__name__],
                           cycle,archived=cycle is not None)
    except (pymysql.MySQLError,ValueError,TimeoutError,ArithmeticError,TypeError,KeyError):
        LOGGER.warning("Wide review unavailable or invalid evidence")
        result={"state":"PARTIAL","reason":"archive_read_or_evidence_unavailable",
                "cycle":cycle}
    return jsonify(serialize(result))


@app.get("/api/v1/parallel/polls")
def parallel_live_polls():
    selected = parallel_selected_device()
    offset, limit = parallel_page_options(100)
    total = one(
        "SELECT COUNT(*) AS n FROM rakurs_modbus_poll_runs "
        "WHERE device_id=%s ", (selected["id"],),
    )
    polls = rows(
        "SELECT poll_uid,observed_at_utc,finished_at_utc,status,quality,"
        "transport,slave_id,request_count,response_count,exception_count "
        "FROM rakurs_modbus_poll_runs "
        "WHERE device_id=%s "
        "ORDER BY observed_at_utc DESC,id DESC LIMIT %s OFFSET %s",
        (selected["id"], limit, offset),
    )
    return jsonify({
        "data_source":"mysql",
        "device_key":selected["device_key"],"offset":offset,"limit":limit,
        "total":total["n"] if total else 0,"polls":serialize(polls),
    })


def latest_raw_register_rows(device_id):
    # The catalog bounds the number of indexed point lookups regardless of
    # archive age. Each lookup retains its own observation timestamp.
    from .full_register_scan import catalog_addresses
    from .register_decoder import plan_candidate_reads
    addresses={(3,a) for a in catalog_addresses()}
    addresses.update((g["function_code"],a) for g in plan_candidate_reads()["requests"]
                     for a in range(g["start_address"],g["start_address"]+g["register_count"]))
    catalog=json.dumps([{"fc":fc,"address":a} for fc,a in sorted(addresses)],
                       separators=(",",":"))
    return rows(
        "SELECT latest.frame_id,latest.observed_at_utc,latest.function_code,"
        "latest.register_address,latest.raw_uint16,latest.quality,latest.ingest_source "
        "FROM JSON_TABLE(%s,'$[*]' COLUMNS (fc INT PATH '$.fc',"
        "address INT PATH '$.address')) AS cat "
        "JOIN LATERAL (SELECT r.frame_id,r.observed_at_utc,r.function_code,"
        "r.register_address,r.raw_uint16,r.quality,r.ingest_source "
        "FROM rakurs_modbus_register_samples AS r "
        "WHERE r.device_id=%s AND r.function_code=cat.fc AND r.register_address=cat.address "
        "AND r.quality='good' AND r.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
        "ORDER BY r.observed_at_utc DESC,r.poll_id DESC,r.frame_id DESC LIMIT 1) AS latest ON TRUE "
        "ORDER BY latest.function_code,latest.register_address",
        (catalog,device_id))


@app.get("/api/v1/parallel/raw-latest")
def parallel_raw_latest():
    from .full_register_scan import catalog_addresses
    selected=parallel_selected_device()
    values=latest_raw_register_rows(selected["id"])
    planned=catalog_addresses()
    found={r["register_address"] for r in values if r["register_address"] in planned}
    return jsonify({"device_key":selected["device_key"],"total":len(values),
                    "catalog_addresses":len(planned),"observed_addresses":len(found),
                    "raw_registers":serialize(values)})


@app.get("/api/v1/parallel/raw")
def parallel_live_raw():
    selected, poll = parallel_live_poll()
    offset, limit = parallel_page_options(500)
    if not poll:
        return jsonify({"device_key":selected["device_key"],"poll":None,
                        "total":0,"raw_registers":[]})
    total = one(
        "SELECT COUNT(*) AS n FROM rakurs_modbus_register_samples "
        "WHERE device_id=%s AND poll_id=%s ",
        (selected["id"], poll["id"]),
    )
    records = rows(
        "SELECT frame_id,observed_at_utc,function_code,register_address,"
        "raw_uint16,quality,ingest_source "
        "FROM rakurs_modbus_register_samples "
        "WHERE device_id=%s AND poll_id=%s "
        "ORDER BY frame_id,register_address LIMIT %s OFFSET %s",
        (selected["id"], poll["id"], limit, offset),
    )
    return jsonify({"device_key":selected["device_key"],
                    "poll":serialize(poll),"offset":offset,"limit":limit,
                    "total":total["n"] if total else 0,
                    "raw_registers":serialize(records)})


@app.get("/api/v1/parallel/bits")
def parallel_live_bits():
    selected, poll = parallel_live_poll()
    offset, limit = parallel_page_options(500)
    if not poll:
        return jsonify({"device_key":selected["device_key"],"poll":None,
                        "total":0,"bits":[]})
    total = one(
        "SELECT COUNT(*) AS n FROM rakurs_modbus_bit_samples "
        "WHERE device_id=%s AND poll_id=%s ",
        (selected["id"], poll["id"]),
    )
    records = rows(
        "SELECT frame_id,observed_at_utc,function_code,bit_address,"
        "bit_value,quality,ingest_source FROM rakurs_modbus_bit_samples "
        "WHERE device_id=%s AND poll_id=%s "
        "ORDER BY frame_id,bit_address LIMIT %s OFFSET %s",
        (selected["id"], poll["id"], limit, offset),
    )
    return jsonify({"device_key":selected["device_key"],
                    "poll":serialize(poll),"offset":offset,"limit":limit,
                    "total":total["n"] if total else 0,"bits":serialize(records)})


@app.get("/api/v1/parallel/frames")
def parallel_live_frames():
    selected, poll = parallel_live_poll()
    offset, limit = parallel_page_options(100)
    if not poll:
        return jsonify({"device_key":selected["device_key"],"poll":None,
                        "total":0,"frames":[]})
    total = one(
        "SELECT COUNT(*) AS n FROM rakurs_modbus_frames "
        "WHERE device_id=%s AND poll_id=%s", (selected["id"], poll["id"]),
    )
    records = rows(
        "SELECT sequence_no,captured_at_utc,function_code,start_address,"
        "requested_count,status,exception_code,error_code,"
        "HEX(request_bytes) AS request_hex,HEX(response_bytes) AS response_hex "
        "FROM rakurs_modbus_frames "
        "WHERE device_id=%s AND poll_id=%s "
        "ORDER BY sequence_no LIMIT %s OFFSET %s",
        (selected["id"], poll["id"], limit, offset),
    )
    return jsonify({"device_key":selected["device_key"],
                    "poll":serialize(poll),"offset":offset,"limit":limit,
                    "total":total["n"] if total else 0,"frames":serialize(records)})


# Site-specific explanations, not new decoder rules. Coverage remains an
# evidence partition; applicability is a separate, non-destructive annotation.
MODBUS_GROUP_UK={
    "Info":"Ідентифікація","Control":"Керування","Settings":"Налаштування",
    "Grid Parameters":"Параметри мережі","Work Mode":"Режим роботи",
    "BMS":"BMS","Meter":"Лічильники","State":"Стан","Battery":"АКБ",
    "Grid":"Мережа","Output":"Вихід","UPS":"Резервний вихід","Load":"Навантаження",
    "Generator/SmartLoad/Microinverter":"Генератор / SmartLoad / мікроінвертор",
    "Generator":"Генератор","PV":"Фотомодулі",
}
MODBUS_FIELD_UK={
    "p3_0016":"Дозвіл увімкнення інвертора",
    "p3_0147":"Стан увімкнення інвертора",
    "p3_0113":"Напруга заряджання BMS","p3_0114":"Напруга розряджання BMS",
    "p3_0115":"Ліміт струму заряджання BMS","p3_0116":"Ліміт струму розряджання BMS",
    "p3_0117":"SOC BMS","p3_0118":"Напруга BMS","p3_0119":"Струм BMS (останній прийнятий звіт)",
    "p3_0120":"Максимальний струм заряджання BMS","p3_0121":"Максимальний струм розряджання BMS",
    "p3_0122":"Попередження АКБ (код BMS)","p3_0123":"Несправність АКБ (код BMS)",
    "p3_0124":"Службовий код BMS","p3_0125":"Тип BMS (код)",
    "p3_0153":"Температура АКБ (звіт інвертора)","p3_0154":"Напруга АКБ (звіт інвертора)",
    "p3_0157":"Стан здоров'я АКБ (SOH)",
    "v1053_0217":"Температура BMS","v1053_0512":"Загальне напрацювання генератора",
    "v1053_0539":"Добове напрацювання генератора",
}
MODBUS_MODULE_LABELS={
    "Serial Number":"Серійний номер","Voltage":"Напруга","Current":"Струм",
    "Max Cell Temperature":"Максимальна температура комірки",
    "Min Cell Temperature":"Мінімальна температура комірки",
    "MOS Temperature":"Температура MOS","Temperature":"Температура",
    "":"SOC","SOH":"SOH","Capacity":"Ємність","Imbalance":"Розбалансування",
    "Max Cell Voltage":"Максимальна напруга комірки","Min Cell Voltage":"Мінімальна напруга комірки",
    "Cycles":"Цикли","MOS":"Стан MOS","Alarm":"Попередження","Fault":"Несправність",
    "Software Version":"Версія ПЗ","Hardware Version":"Версія обладнання",
}


def annotate_modbus_availability(data,device):
    """Keep historical missing count intact; explain each absent catalog row.

    Only the verified registered site pair receives site-specific explanations.
    No current poll, synthetic values, or assumptions about module count.
    """
    site=device.get("model")=="SUN-20K-SG05LP3-EU-SM2" and device.get("member_verified")==1 and device.get("transport_verified")==1 and device.get("kind")=="inverter"
    slot=device.get("slot_no")
    site=site and slot in (1,2) and device.get("device_key")==f"deye_inverter_{slot}"
    counts={}
    for row in data:
        key=row.get("field_key","")
        group=row.get("group_name","")
        name=row.get("field_name","")
        module=re.fullmatch(r"Battery ([1-9]|1[0-9]|20)",group or "")
        if key in MODBUS_FIELD_UK:
            row["field_name_uk"]=MODBUS_FIELD_UK[key]
        if module:
            prefix=group
            suffix=name[len(prefix):].strip() if isinstance(name,str) and (name==prefix or name.startswith(prefix+" ")) else None
            row["group_name_uk"]="Група АКБ у каталозі "+module[1]
            if suffix in MODBUS_MODULE_LABELS:
                row["field_name_uk"]="Модуль "+module[1]+" · "+MODBUS_MODULE_LABELS[suffix]
        elif group in MODBUS_GROUP_UK:
            row["group_name_uk"]=MODBUS_GROUP_UK[group]
        if row.get("coverage_state")!="missing":
            continue
        if row.get("binding_active"):
            code,label="active_without_record","Активне правило · немає вимірювання"
        elif site and module:
            code,label="extended_battery_unavailable","Немає підтверджених даних розширеного батарейного протоколу через цей інвертор"
        elif site and key in {f"p3_{i:04d}" for i in range(233,245)}:
            code,label="not_applicable_mppt","Не застосовується: PV5–PV8 поза підтвердженим профілем MPPT"
        elif site and slot==2 and (key in {f"p3_{i:04d}" for i in range(113,126)} or key=="v1053_0217"):
            code,label="not_applicable_can","BMS CAN підключено лише до Deye №1"
        elif site and slot==2 and key=="p3_0153":
            code,label="source_unavailable","Температура від Deye №2 не підтверджена; BMS CAN на Deye №1"
        elif site and key in {"p3_0142","p3_0143","p3_0195"}:
            code,label="loss_calculation_unverified","Розрахунок втрат потребує підтвердження фізичної моделі"
        elif row.get("derived"):
            code,label="derived_not_commissioned","Розрахункове поле · правило не введено"
        elif site and key in {"p3_0204","p3_0205","p3_0206","p3_0207"}:
            code,label="alternative_mapping_unverified","Альтернативна адреса навантаження · не підтверджена"
        elif site and key=="p3_0014":
            code,label="sentinel_observed","Раніше отримано 0xFFFF; значення не підтверджене"
        elif site and key=="p3_0030":
            code,label="mapping_conflict","Перетин з чинним правилом регістра 129"
        elif site and key=="p3_0114":
            code,label="source_unverified","Напруга розряджання BMS не підтверджена"
        else:
            code,label="uncommissioned","Немає підтвердженого правила або вимірювання"
        row["missing_reason"]=code
        row["missing_reason_uk"]=label
        counts[code]=counts.get(code,0)+1
    return counts


@app.get("/api/v1/parallel/modbus-fields")
def parallel_device_modbus():
    device = parallel_selected_device()
    return modbus_inventory_response(device,device["id"])


def modbus_inventory_response(device, selected):
    """Both register views use the same underlying device and annotation contract."""
    from .archive_integrity import address_inventory, register_policy_report
    data = latest_modbus_fields(selected if selected is not None else -1)
    coverage = modbus_coverage(data)
    reasons = annotate_modbus_availability(data,device)
    inventory = address_inventory(data)
    policy = register_policy_report(data)
    found = one("SELECT COUNT(*) AS n FROM rakurs_modbus_register_inventory")
    return jsonify(serialize(dict(
        data_source="mysql",device_key=device.get("device_key"),slot_no=device.get("slot_no"),
        model=device.get("model"),primary_device_id=selected,register_count=found["n"] if found else 0,
        fields=data,count=len(data),coverage=coverage,missing_reasons=reasons,
        catalog=modbus_catalog_counts(data),address_inventory=inventory,register_policy=policy,
        verified_only=False,aggregate_verified=False,aggregation_verified=False)))


@app.get("/api/v1/modbus/extended-day")
def modbus_extended_day():
    from .archive_integrity import channel_day
    device = parallel_selected_device()
    try:
        day = datetime.strptime(request.args.get("day",""),"%Y-%m-%d").date()
        if not 2000<=day.year<=2100:
            raise ValueError
    except ValueError:
        abort(400,description="Оберіть добу для аналізу розширених адрес")
    try:
        devices = parallel_registered_devices()
        if not any(d["slot_no"]==device["slot_no"] and d["id"]==device["id"]
                   and d["device_key"]==device["device_key"] for d in devices):
            raise ValueError("Device changed")
        report = channel_day(conn(),devices,day,extended_slot=device["slot_no"])
        return jsonify(serialize(dict(report,data_source="mysql",device_key=device["device_key"])))
    except (pymysql.MySQLError,TimeoutError,ValueError,TypeError,KeyError,ArithmeticError):
        LOGGER.warning("Extended register history unavailable")
        return jsonify(dict(state="unavailable",reason="archive_read_or_budget_unavailable"))


def latest_modbus_fields(device_id,*,field_key=None):
    """Indexed exact latest-row lookup; preserve legacy records but label provenance.

    A catalog flag or good quality alone is not physical decoder evidence.
    Current revision, physical membership and exact archived poll/frame must match.
    The latest row remains visible even if its provenance fails.
    """
    # Resolve a single catalog key to a literal numeric PK prefix before
    # reading samples. GROUP BY/MAX with a scalar catalog subquery can
    # choose a growing device-wide scan even for a single field.
    if field_key is not None:
        catalog=rows("SELECT id FROM rakurs_modbus_fields WHERE field_key=%s",(field_key,))
        if not catalog:
            return []
        if len(catalog)!=1:
            raise ValueError("Ambiguous field catalog")
        field_id=catalog[0]["id"]
        newest=("SELECT device_id,field_id,observed_at_utc AS latest_at "
                "FROM rakurs_modbus_field_samples FORCE INDEX (PRIMARY) "
                "WHERE device_id=%s AND field_id=%s ORDER BY observed_at_utc DESC LIMIT 1")
        catalog_filter=" WHERE f.id=%s"
        args=(device_id,device_id,field_id,field_id)
    else:
        newest=("SELECT device_id,field_id,MAX(observed_at_utc) AS latest_at "
                "FROM rakurs_modbus_field_samples FORCE INDEX (PRIMARY) WHERE device_id=%s "
                "GROUP BY device_id,field_id")
        catalog_filter=""
        args=(device_id,device_id)
    return rows(
        "SELECT f.field_key,f.group_name,f.field_name,f.platform,f.unit,f.registers_json,"
        "b.function_code AS binding_fc,b.start_address AS binding_start,b.word_count AS binding_count,"
        "JSON_EXTRACT(b.rule_json,'$.word_offsets') AS binding_offsets,"
        "f.derived,f.verified,m.value_decimal,m.value_text,m.quality,m.observed_at_utc,m.ingest_source,"
        "e.poll_id AS evidence_poll_id,e.frame_id AS evidence_frame_id,e.mapping_revision AS evidence_mapping_revision,"
        "rp.ingest_source AS evidence_raw_source,"
        "CASE WHEN b.enabled=1 AND d.serial_number=b.serial_number AND p.member_kind='physical' "
        "AND p.member_verified=1 AND p.transport_verified=1 THEN 1 ELSE 0 END AS binding_active,"
        "CASE WHEN b.enabled=1 AND d.serial_number=b.serial_number AND p.member_kind='physical' "
        "AND p.member_verified=1 AND p.transport_verified=1 AND m.quality='good' "
        "AND m.ingest_source='rakurs_verified_decoder' AND (e.mapping_revision=b.mapping_revision OR COALESCE(JSON_CONTAINS(b.identity_variants_json,JSON_OBJECT('base_revision',b.mapping_revision,'mapping_revision',e.mapping_revision)),0)=1) "
        "AND e.signal_id <=> b.signal_id "
        "AND rp.slave_id=p.modbus_address AND rp.transport IN ('gateway','modbus-tcp') "
        "AND rp.ingest_source IN ('rakurs_poll_worker','rakurs_full_scan') "
        "AND rp.status='complete' AND rp.quality='good' AND rp.request_count=rp.response_count "
        "AND rp.response_count>0 AND rp.exception_count=0 AND fp.poll_id IS NOT NULL "
        "AND rf.status='ok' AND rf.function_code=b.function_code AND rf.function_code IN (3,4) "
        "AND rf.captured_at_utc=m.observed_at_utc AND rf.start_address<=b.start_address "
        "AND b.start_address+COALESCE(CAST(JSON_UNQUOTE(JSON_EXTRACT(b.rule_json,'$.word_offsets[last]')) AS UNSIGNED)+1,b.word_count) "
        "<=rf.start_address+rf.requested_count "
        "AND m.observed_at_utc<=UTC_TIMESTAMP(6) "
        "AND (m.value_decimal IS NOT NULL OR m.value_text IS NOT NULL) THEN 1 ELSE 0 END AS physical_verified,"
        "CASE WHEN m.observed_at_utc>UTC_TIMESTAMP(6) THEN -1 "
        "ELSE TIMESTAMPDIFF(SECOND,m.observed_at_utc,UTC_TIMESTAMP(6)) END AS age_seconds "
        "FROM rakurs_modbus_fields f "
        "LEFT JOIN rakurs_devices d ON d.id=%s AND d.kind='inverter' "
        "LEFT JOIN rakurs_parallel_members p ON p.device_id=d.id "
        "LEFT JOIN rakurs_decoder_bindings b ON b.device_id=d.id AND b.field_id=f.id "
        "LEFT JOIN ("+newest+") AS newest ON newest.field_id=f.id "+
        "LEFT JOIN rakurs_modbus_field_samples m FORCE INDEX (PRIMARY) ON m.device_id=newest.device_id "
        "AND m.field_id=newest.field_id AND m.observed_at_utc=newest.latest_at "
        "LEFT JOIN rakurs_decoded_evidence e ON e.device_id=m.device_id AND e.field_id=m.field_id "
        "AND e.observed_at_utc=m.observed_at_utc "
        "LEFT JOIN rakurs_modbus_poll_runs rp ON rp.id=e.poll_id AND rp.device_id=m.device_id "
        "LEFT JOIN rakurs_modbus_frames rf ON rf.id=e.frame_id AND rf.poll_id=rp.id AND rf.device_id=m.device_id "
        "LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=rp.id"
        +catalog_filter+" ORDER BY f.id LIMIT 700",
        args)



# Archived configuration only; these are not the grid-state screening thresholds.
GRID_PROTECTION_FIELDS = {
    "p3_0055": (138, None, None),
    "p3_0101": (180, "s", Decimal("65534")),
    "p3_0102": (183, None, None),
    "p3_0103": (185, "V", Decimal("400")),
    "p3_0104": (186, "V", Decimal("400")),
    "p3_0105": (187, "Hz", Decimal("70")),
    "p3_0106": (188, "Hz", Decimal("70")),
}


def grid_protection_fields(records):
    from .archive_integrity import selected_words
    result = {}
    for key, (address, unit, maximum) in GRID_PROTECTION_FIELDS.items():
        matches = [r for r in records if r["field_key"] == key]
        item = dict(address=address, unit=unit, state="missing", value=None,
                    observed_at_utc=None, age_seconds=None, poll_id=None,
                    frame_id=None, mapping_revision=None)
        result[str(address)] = item
        if not matches:
            continue
        if len(matches) != 1:
            item["state"] = "ambiguous"
            continue
        row = matches[0]
        item["state"] = "unverified"
        if not row.get("binding_active") or not row.get("physical_verified"):
            continue
        if row.get("binding_fc") != 3 or selected_words(row) != [address] or row.get("unit") != unit:
            item["state"] = "binding_mismatch"
            continue
        age = row.get("age_seconds")
        if type(age) is not int or age < 0 or not isinstance(row.get("observed_at_utc"), datetime):
            item["state"] = "invalid_timestamp"
            continue
        if (not all(type(row.get(k)) is int and row[k] > 0
                    for k in ("evidence_poll_id","evidence_frame_id")) or
                not re.fullmatch(r"[0-9a-f]{64}",str(row.get("evidence_mapping_revision","")))):
            continue
        item["state"] = "invalid_value"
        if unit is None:
            value = row.get("value_text")
            if (not isinstance(value,str) or not re.fullmatch(r"[0-9a-fA-F]{4}",value)
                    or row.get("value_decimal") is not None):
                continue
            value = value.upper()
        else:
            try:
                value = Decimal(str(row.get("value_decimal")))
                if (row.get("value_text") is not None or not value.is_finite()
                        or not 0 <= value <= maximum
                        or (unit == "s" and value != value.to_integral_value())):
                    continue
            except (ArithmeticError, ValueError, TypeError):
                continue
        item.update(state="fresh" if age <= 600 else "archived",
                    value=value, age_seconds=age, observed_at_utc=row["observed_at_utc"],
                    poll_id=row["evidence_poll_id"], frame_id=row["evidence_frame_id"],
                    mapping_revision=row["evidence_mapping_revision"])
    return result


def grid_protection_comparisons(slots):
    result = {}
    for _,(address,unit,_) in GRID_PROTECTION_FIELDS.items():
        key = str(address)
        a,b = (slots.get(slot,{}).get(key,{}) for slot in ("1","2"))
        fresh = a.get("state") == b.get("state") == "fresh"
        result[key] = dict(state=("equal" if a["value"] == b["value"] else "different") if fresh else "unavailable",
                           capture_skew_seconds=abs((a["observed_at_utc"]-b["observed_at_utc"]).total_seconds()) if fresh else None)
    return result


@app.get("/api/v1/grid/protection-settings")
def grid_protection_settings():
    slots = {}
    for d in parallel_registered_devices():
        slot = d["slot_no"]
        if (slot not in (1,2) or d["device_key"] != f"deye_inverter_{slot}" or
                d["kind"] != "inverter" or d["model"] != "SUN-20K-SG05LP3-EU-SM2" or
                d["member_verified"] != 1 or d["transport_verified"] != 1):
            continue
        key = str(slot)
        if key in slots:
            raise ValueError("Duplicate verified grid protection slot")
        slots[key] = grid_protection_fields(latest_modbus_fields(d["id"]))
    return jsonify(serialize(dict(method="grid-protection-archive-v1", data_source="mysql",
        slots=slots, comparisons=grid_protection_comparisons(slots), age_limit_seconds=600,
        atomic_snapshot=False, voltage_basis_verified=False, firmware_semantics_verified=False,
        physical_protection_verified=False, reconnect_observed=False,
        history_thresholds_changed=False, control_commands=False)))


# Exact commissioned field addresses, not an alternative source of live status.
DEVICE_DIAGNOSTIC_FIELDS = {
    "p3_0001": ([0], None, "text"),
    "p3_0002": ([1], None, "address"),
    "p3_0003": ([2], None, "hex"),
    "p3_0004": ([3,4,5,6,7], None, "serial"),
    "p3_0005": ([10], None, "hex"),
    "p3_0006": ([12], None, "hex"),
    "p3_0007": ([13], None, "hex"),
    "p3_0008": ([11,14,15], None, "hex"),
    "p3_0009": ([16,17,18], None, "hex"),
    "p3_0010": ([20,21], "W", "power"),
    "p3_0011": ([22], None, "count"),
    "p3_0012": ([22], None, "count"),
    "p3_0122": ([220], None, "hex"),
    "p3_0123": ([221], None, "hex"),
    "p3_0124": ([222], None, "hex"),
    "p3_0125": ([223], None, "hex"),
    "p3_0146": ([500], None, "state"),
    "p3_0147": ([551], None, "switch"),
    "p3_0148": ([552], None, "mask"),
    "p3_0149": ([552], None, "bit"),
    "p3_0150": ([552], None, "bit"),
    "p3_0151": ([553,554], None, "mask"),
    "p3_0152": ([555,556,557,558], None, "mask"),
}
DEVICE_DIAGNOSTIC_BMS = frozenset(f"p3_{n:04d}" for n in range(122,126))


def device_diagnostic_fields(records, device, scope):
    from .archive_integrity import selected_words, P3_STATES
    result = {}
    for key,(addresses,unit,kind) in DEVICE_DIAGNOSTIC_FIELDS.items():
        if (key in DEVICE_DIAGNOSTIC_BMS) != (scope == "bms"):
            continue
        budget = 600 if scope == "bms" else 300 if key < "p3_0100" else 120
        item = dict(key=key, addresses=addresses, fc=3, unit=unit, kind=kind,
                    state="missing", value=None, active_bits=None, reference=None,
                    age_seconds=None, age_limit_seconds=budget, observed_at_utc=None,
                    frame_id=None, poll_id=None, mapping_revision=None)
        result[key] = item
        matches = [r for r in records if r["field_key"] == key]
        if not matches:
            continue
        if len(matches) != 1:
            item["state"] = "ambiguous"
            continue
        r = matches[0]
        if not r.get("physical_verified") or not r.get("binding_active"):
            item["state"] = "unverified" if r.get("observed_at_utc") is not None else "missing"
            continue
        if r.get("binding_fc") != 3 or selected_words(r) != addresses or r.get("unit") != unit:
            item["state"] = "binding_mismatch"
            continue
        age = r.get("age_seconds")
        if type(age) is not int or age < 0 or not isinstance(r.get("observed_at_utc"),datetime):
            item["state"] = "invalid_timestamp"
            continue
        if (not all(type(r.get(k)) is int and r[k] > 0 for k in ("evidence_poll_id","evidence_frame_id"))
                or not re.fullmatch(r"[0-9a-f]{64}",str(r.get("evidence_mapping_revision","")))):
            item["state"] = "unverified"
            continue
        item["state"] = "invalid_value"
        num,txt = r.get("value_decimal"),r.get("value_text")
        bits,reference = None,None
        if kind in ("address","power","state","bit"):
            if txt is not None:
                continue
            try:
                n = Decimal(str(num))
                lo,hi = {"address":(1,247),"power":(1,40000),"state":(0,65535),"bit":(0,1)}[kind]
                if not n.is_finite() or not lo <= n <= hi or (kind != "power" and n != n.to_integral_value()):
                    continue
                value = format(n,"f") if kind == "power" else str(int(n))
                if kind == "state":
                    reference = P3_STATES.get(int(n))
            except (ValueError,TypeError,ArithmeticError):
                continue
        else:
            if num is not None or not isinstance(txt,str) or not txt:
                continue
            if kind == "mask":
                try:
                    mask = json.loads(txt)
                    value = mask["raw"]
                    if not isinstance(value,str) or not re.fullmatch(r"0x[0-9A-F]{"+str(4*len(addresses))+r"}",value):
                        continue
                    bits = [i for i in range(16*len(addresses)) if int(value,16)&(1<<i)]
                    if (not isinstance(mask["bits"],list) or any(type(b) is not int for b in mask["bits"])
                            or mask["bits"] != bits):
                        continue
                except (ValueError,TypeError,KeyError):
                    continue
            else:
                value = txt
                if kind == "hex":
                    if not re.fullmatch(r"[0-9A-F]{"+str(4*len(addresses))+r"}",txt):
                        continue
                    value = "0x"+txt
                elif kind == "serial":
                    if txt != device["serial_number"]:
                        continue
                elif kind == "count":
                    if not re.fullmatch(r"[0-9]{1,2}",txt):
                        continue
                elif kind == "switch":
                    if txt not in ("Power on","Power off"):
                        continue
                elif len(txt)>128:
                    continue
        item.update(state="fresh" if age<=budget else "archived",value=value,
                    active_bits=bits,reference=reference,age_seconds=age,
                    observed_at_utc=r["observed_at_utc"],frame_id=r["evidence_frame_id"],
                    poll_id=r["evidence_poll_id"],mapping_revision=r["evidence_mapping_revision"])
    return result


@app.get("/api/v1/device/diagnostics")
def device_diagnostics():
    scope=request.args.get("scope","inverter")
    if scope not in ("inverter","bms"):
        abort(400,description="Некоректна область діагностики")
    d=parallel_selected_device()
    slot=d["slot_no"]
    if (slot not in (1,2) or d["device_key"]!=f"deye_inverter_{slot}" or
            d["kind"]!="inverter" or d["model"]!="SUN-20K-SG05LP3-EU-SM2" or
            d["member_verified"]!=1 or d["transport_verified"]!=1 or
            (scope=="bms" and slot!=1)):
        abort(404,description="Немає підтвердженого джерела діагностики")
    return jsonify(serialize(dict(method="device-diagnostics-archive-v1",data_source="mysql",
        scope=scope,slot=slot,device_key=d["device_key"],transport_unit_id=d["modbus_address"],
        fields=device_diagnostic_fields(latest_modbus_fields(d["id"]),d,scope),
        atomic_snapshot=False,firmware_semantics_verified=False,physical_state_verified=False,
        control_commands=False)))


# TOU is an observed configuration, not a forecast of grid availability.
TOU_SETTINGS_KEYS = tuple(f"p3_{n:04d}" for n in (17,21,27,28,29,33,34,35,43,45,46,47,48,*range(65,96),161))
TOU_BMS_KEYS = tuple(f"p3_{n:04d}" for n in range(113,126))

def tou_evidence(rows, keys):
    result={}
    for row in rows:
        key=row.get("field_key")
        if key not in keys or not row.get("physical_verified"):
            continue
        age=row.get("age_seconds")
        if age is None or age < 0:
            continue
        value=row.get("value_text")
        if value is None:
            value=row.get("value_decimal")
        if value is None:
            continue
        if key=="p3_0119":
            # Same ambiguous-current policy as physical_metadata_reports.
            try:
                current=Decimal(str(row.get("value_decimal")))
                if (row.get("unit")!="A" or row.get("value_text") is not None or
                    not current.is_finite() or not -1000<=current<=1000 or
                    current in (0,-1) or current!=current.to_integral_value()):
                    continue
            except (ArithmeticError,ValueError,TypeError):
                continue
        result[key]={"value":str(value),"unit":row.get("unit"),"age_seconds":age,
                     "observed_at_utc":row["observed_at_utc"],
                     "poll_id":row["evidence_poll_id"],"frame_id":row["evidence_frame_id"],
                     "mapping_revision":row["evidence_mapping_revision"]}
    return result


def tou_clock_observation(record):
    """Compare local wall clock at its own capture, not to the current time.

    No inference of timezone configuration or permanent synchronization.
    Archived observations may be useful historically, but are not live proof.
    """
    if not record:
        return {"state":"missing","observation":None,"offset_from_kyiv_seconds":None}
    result={"state":"invalid","observation":record,"offset_from_kyiv_seconds":None}
    try:
        local=datetime.fromisoformat(record["value"])
        stamp=record["observed_at_utc"]
        if not isinstance(stamp,datetime):
            return result
        if local.tzinfo is not None:
            return result
        captured=stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
        expected=captured.astimezone(ZoneInfo("Europe/Kyiv")).replace(tzinfo=None)
        delta=(local-expected).total_seconds()
        result["offset_from_kyiv_seconds"]=delta
        result["state"]=("archived" if record["age_seconds"]>120 else
                         "matches_kyiv_at_capture" if abs(delta)<=5 else "differs_from_kyiv_at_capture")
    except (ValueError,TypeError,KeyError,OverflowError):
        pass
    return result

def battery_setting_pairs(slots):
    """Compare reported values, never infer physical capacity, current sharing or SOH."""
    results={}
    for n,addr,unit in ((21,102,"Ah"),(161,592,"Ah"),(27,108,"A"),(28,109,"A"),
                        (33,115,"%"),(34,116,"%"),(35,117,"%")):
        key=f"p3_{n:04d}"
        pair=[slots.get(k,{}).get("settings",{}).get(key) for k in ("1","2")]
        entry=results[key]=dict(address=addr,unit=unit,state="missing",difference=None)
        if not all(pair):
            continue
        entry["state"]="invalid"
        try:
            values=[Decimal(str(r["value"])) for r in pair]
            if not all(r["unit"]==unit and type(r["age_seconds"]) is int and r["age_seconds"]>=0
                       and r.get("numeric",False) and r.get("words")==[addr] and r.get("fc")==3
                       and v.is_finite() and 0<=v<(101 if unit=="%" else 65535)
                       and (unit!="%" or int(v)==v) and (unit!="Ah" or v>0)
                       for r,v in zip(pair,values)):
                continue
        except (ValueError,ArithmeticError,TypeError,KeyError):
            continue
        entry.update(state="equal" if values[0]==values[1] else "different",
                     difference=values[0]-values[1],oldest_seconds=max(r["age_seconds"] for r in pair))
    return results


def tou_archive_report():
    slots={}
    for d in parallel_registered_devices():
        slot=d["slot_no"]
        if (slot not in (1,2) or d["device_key"]!=f"deye_inverter_{slot}" or
            d["kind"]!="inverter" or d["model"]!="SUN-20K-SG05LP3-EU-SM2" or
            d["member_verified"]!=1 or d["transport_verified"]!=1):
            continue
        records=latest_modbus_fields(d["id"])
        settings=tou_evidence(records,TOU_SETTINGS_KEYS)
        from .archive_integrity import selected_words
        for r in records:
            if r["field_key"] in settings:
                settings[r["field_key"]].update(fc=r.get("binding_fc"),words=selected_words(r),
                    numeric=r.get("value_decimal") is not None and r.get("value_text") is None)
        slots[str(slot)]={"settings":settings,"bms":tou_evidence(records,TOU_BMS_KEYS) if slot==1 else {},
                          "clock":tou_clock_observation(tou_evidence(records,("p3_0015",)).get("p3_0015"))}
    keys=tuple(f"p3_{n:04d}" for n in range(65,96))
    def complete(slot):
        fields=slots.get(slot,{}).get("settings",{})
        return all(k in fields for k in keys)
    agreement=None
    if complete("1") and complete("2"):
        agreement=all(slots["1"]["settings"][k]["value"]==slots["2"]["settings"][k]["value"] for k in keys)
    # A deliberately explicit scenario input, never an asserted physical limit.
    comparisons=battery_setting_pairs(slots)
    low=comparisons["p3_0035"]
    reserve=None
    if low["state"]=="equal" and low["oldest_seconds"]<600:
        reserve=int(Decimal(slots["1"]["settings"]["p3_0035"]["value"]))
    return {"method":"tou-archive-v1","data_source":"mysql","slots":slots,
        "schedule_values_match":agreement,"schedule_verified":False,"atomic_snapshot":False,
        "clock_verified":False,"physical_limits_verified":False,"control_commands":False,
        "grid_availability_verified":False,"scenario_reserve_candidate_pct":reserve,
        "setting_pairs":comparisons,"physical_capacity_verified":False}


@app.get("/api/v1/battery/tou-settings")
def battery_tou_settings():
    return jsonify(serialize(tou_archive_report()))


def modbus_coverage(data):
    result=dict(catalog=len(data),active=0,verified=0,fresh=0,archived=0,unverified=0,missing=0,active_without_evidence=0)
    for row in data:
        active=bool(row.get("binding_active"))
        verified=bool(row.get("physical_verified"))
        present=row.get("value_decimal") is not None or row.get("value_text") is not None
        age=row.get("age_seconds")
        result["active"]+=int(active)
        result["verified"]+=int(verified)
        result["active_without_evidence"]+=int(active and not verified)
        if verified:
            state="fresh" if age is not None and 0<=age<=120 else "archived"
        else:
            state="unverified" if present else "missing"
        result[state]+=1
        row["coverage_state"]=state
    return result


def modbus_catalog_counts(fields):
    addresses=set()
    for field in fields:
        value=field.get("registers_json")
        if isinstance(value,str):
            try:value=json.loads(value)
            except (ValueError,TypeError):continue
        if isinstance(value,list):
            addresses.update(n for n in value if type(n) is int and 0<=n<=65535)
    return {"field_count":len(fields),"unique_field_addresses":len(addresses)}


@app.get("/api/v1/modbus-fields")
def modbus_fields():
    if request.args.get("summary")=="1":
        fields=rows("SELECT registers_json FROM rakurs_modbus_fields")
        return jsonify({"data_source":"mysql","catalog":modbus_catalog_counts(fields)})
    selected = selected_overview_device_id()
    device=next((d for d in parallel_registered_devices() if d.get("id")==selected),{}) if selected is not None else {}
    return modbus_inventory_response(device,selected)


# Administrative configuration writes are restricted to dedicated config
# tables; the web service never writes measurement or Modbus register tables.
from .config_api import register as register_config_api
register_config_api(app, rows=rows, one=one, conn=conn)

# JSONL file intake is filesystem-only and uses the existing authorization.
from .jsonl_intake import register as register_jsonl_intake
register_jsonl_intake(app, rows=rows)
from .import_job_api import register as register_import_job_api
register_import_job_api(app)

# Register MySQL-backed authorization after all application routes exist.
from .auth import init_auth
init_auth(app, lambda sql, params=(): one(sql, params), lambda: conn())
