"""Bounded administrator JSONL intake. Private storage and explicit isolated import dispatch."""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import re
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import unquote

from flask import g, jsonify, request, session

MAX_BYTES = 20 * 1024 * 1024
MAX_ROWS = 100_000
MAX_LINE = 1024 * 1024
MAX_FILES = 20
MAX_TOTAL = 200 * 1024 * 1024
DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class InvalidFile(ValueError):
    pass


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidFile("Повторний ключ JSON")
        result[key] = value
    return result


def _constant(_value):
    raise InvalidFile("Недопустима числова константа")


def inspect_jsonl(raw):
    if not raw or len(raw) > MAX_BYTES:
        raise InvalidFile("Некоректний розмір файлу")
    try:
        raw.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise InvalidFile("Потрібне кодування UTF-8") from exc
    lines = raw.split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    if not lines or len(lines) > MAX_ROWS:
        raise InvalidFile("Некоректна кількість рядків")
    for number, line in enumerate(lines, 1):
        if number == 1 and line.startswith(b"\xef\xbb\xbf"):
            line = line[3:]
        if not line.strip() or len(line) > MAX_LINE:
            raise InvalidFile(f"Рядок {number}: порожній або завеликий")
        try:
            value = json.loads(line.decode("utf-8"), object_pairs_hook=_unique,
                               parse_float=Decimal, parse_constant=_constant)
            if not isinstance(value, dict):
                raise InvalidFile("Очікується JSON-об'єкт")
        except (ValueError, RecursionError, InvalidOperation) as exc:
            raise InvalidFile(f"Рядок {number}: некоректний JSON-об'єкт") from exc
    return {"bytes": len(raw), "rows": len(lines),
            "sha256": hashlib.sha256(raw).hexdigest()}


def _inbox():
    configured = os.environ.get("RAKURS_JSONL_INBOX")
    if not configured:
        raise OSError("Intake is not provisioned")
    root = Path(configured)
    meta = root.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.geteuid() or meta.st_mode & 0o077:
        raise OSError("Unsafe intake directory")
    return root


def _filename(header):
    try:
        name = unquote(header, encoding="utf-8", errors="strict")
    except UnicodeError as exc:
        raise InvalidFile("Некоректна назва файлу") from exc
    if (not name.lower().endswith(".jsonl") or len(name) > 200 or
            "/" in name or "\\" in name or any(ord(c) < 32 or ord(c) == 127 for c in name)):
        raise InvalidFile("Некоректна назва файлу")
    return name


def _error(message, status):
    return jsonify(error=message), status


def _read_received(root, digest, filename, limit):
    """Read only regular files in the private digest directory, without following links."""
    if not DIGEST.fullmatch(digest) or filename not in {"source.jsonl", "receipt.json"}:
        raise InvalidFile("Некоректний ідентифікатор файлу")
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        directory_fd = os.open(digest, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                               dir_fd=root_fd)
        try:
            directory_meta = os.fstat(directory_fd)
            if directory_meta.st_uid != os.geteuid() or directory_meta.st_mode & 0o077:
                raise OSError("Unsafe receipt directory")
            fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=directory_fd)
            try:
                meta = os.fstat(fd)
                if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                        or meta.st_size > limit):
                    raise OSError("Unsafe receipt file")
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    raw = stream.read(limit + 1)
                if len(raw) > limit:
                    raise OSError("Receipt file exceeds limit")
                return raw
            finally:
                os.close(fd)
        finally:
            os.close(directory_fd)
    finally:
        os.close(root_fd)


def _receipts(root):
    entries = []
    for path in root.iterdir():
        if not DIGEST.fullmatch(path.name):
            continue
        receipt = json.loads(_read_received(root, path.name, "receipt.json", 4096))
        if (not isinstance(receipt, dict) or receipt.get("sha256") != path.name
                or not isinstance(receipt.get("received_at_utc"), str)):
            raise InvalidFile("Некоректний протокол приймання")
        entries.append(receipt)
    return sorted(entries, key=lambda item: item["received_at_utc"], reverse=True)


def _store(root, raw, receipt):
    lock = os.open(root / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        destination = root / receipt["sha256"]
        if destination.exists():
            return False
        directories = [item for item in root.iterdir() if item.is_dir()]
        # Include abandoned temporary directories in the quota: fail closed.
        total = sum(entry.stat().st_size for folder in directories for entry in folder.iterdir()
                    if entry.is_file())
        if len(directories) >= MAX_FILES or total + len(raw) + 4096 > MAX_TOTAL:
            raise InvalidFile("Вичерпано квоту сховища приймання")
        pending = Path(tempfile.mkdtemp(prefix=".pending-", dir=root))
        try:
            for name, payload in (
                ("source.jsonl", raw),
                ("receipt.json", json.dumps(receipt, ensure_ascii=False).encode("utf-8")),
            ):
                fd = os.open(pending / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
            dir_fd = os.open(pending, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
            pending.rename(destination)
            root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(root_fd)
            finally:
                os.close(root_fd)
        finally:
            if pending.exists():
                shutil.rmtree(pending)
        return True
    finally:
        os.close(lock)



# Fixed metadata allowlist; no record values, dynamic SQL, or import permission.
ARCHIVE_COLUMNS = {
    "rakurs_devices": {"id", "serial_number"},
    "rakurs_signals": {"id", "signal_key"},
    "rakurs_modbus_fields": {"id"},
    "rakurs_modbus_frames": {"id", "device_id", "poll_id", "captured_at_utc"},
    "rakurs_modbus_poll_runs": {"id", "device_id", "observed_at_utc"},
    "rakurs_decoder_bindings": {"device_id", "field_id", "mapping_revision", "enabled"},
    "rakurs_modbus_field_samples": {"device_id", "field_id", "observed_at_utc"},
    "rakurs_samples": {"device_id", "signal_id", "observed_at_utc"},
    "rakurs_decoded_evidence": {"device_id", "field_id", "observed_at_utc", "frame_id"},
    "rakurs_historical_replay_evidence": {"frame_id", "field_id", "policy", "proof_json"},
}


def archive_schema_report(rows):
    names = tuple(sorted(ARCHIVE_COLUMNS))
    sql = (
        "SELECT c.TABLE_NAME AS table_name, c.COLUMN_NAME AS column_name, "
        "t.ENGINE AS engine FROM information_schema.COLUMNS c "
        "JOIN information_schema.TABLES t ON t.TABLE_SCHEMA=c.TABLE_SCHEMA "
        "AND t.TABLE_NAME=c.TABLE_NAME "
        "WHERE c.TABLE_SCHEMA=DATABASE() AND c.TABLE_NAME IN ("
        + ",".join(["%s"] * len(names)) + ")"
    )
    found = {}
    engines = {}
    for item in rows(sql, names):
        name = item["table_name"]
        if name not in ARCHIVE_COLUMNS:
            continue
        found.setdefault(name, set()).add(item["column_name"])
        engines[name] = item["engine"]
    tables = []
    for name in names:
        missing = sorted(ARCHIVE_COLUMNS[name] - found.get(name, set()))
        engine = engines.get(name)
        state = ("not_visible" if name not in found else
                 "incompatible" if missing or engine != "InnoDB" else "visible")
        tables.append({"table": name, "state": state, "engine": engine,
                       "missing_columns": missing})
    return {"scope": "schema_metadata_only", "tables": tables,
            "visible": sum(t["state"] == "visible" for t in tables),
            "expected": len(tables), "database_writes": 0,
            "record_validation": "not_performed", "import_available": False}



# Independent versioned format for read-only numeric signal reconciliation.
# No raw frame replay, decoder approval, SQL generation or import decisions.
AUDIT_FORMAT = "rakurs.signal-audit.v1"
AUDIT_MAX_ROWS = 1000
AUDIT_KEYS = {"format", "device_id", "signal_id", "observed_at_utc", "value_decimal"}
AUDIT_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z\Z")
AUDIT_DECIMAL = re.compile(r"-?(?:0|[1-9]\d{0,14})(?:\.\d{1,9})?\Z")


# Exact retained evidence package, not a decoder mapping or an import policy.
CONDITIONAL_FORMAT = "rakurs.conditional-candidate.v1"
V1066_DIGEST = "bfafc001ea655db79d851b8cac8975e7153289255e2a4ccccd2f3c480dac1314"
V1066_FRAMES = {1271477, 1271506, 1271534, 1271538}
V1066_FIELDS = {153,154,155,156,160,161,180,185,186,187,188,189,190,191,192,193,194}


def conditional_review(raw):
    """Inspect only the pinned private V1066 evidence. Never access MySQL."""
    info = inspect_jsonl(raw)
    if info["sha256"] != V1066_DIGEST or info["rows"] != 68:
        raise InvalidFile("Не підтверджено цілісність умовного пакета V1066")
    seen = set()
    candidates = []
    signal_count = 0
    for line in raw.decode("utf-8").splitlines():
        r = json.loads(line, object_pairs_hook=_unique, parse_constant=_constant)
        pair = (r.get("frame_id"), r.get("field_id"))
        if (r.get("format") != CONDITIONAL_FORMAT or r.get("scope") != "V1066_R12_TRANSIENT"
                or r.get("device_id") != 1 or pair[0] not in V1066_FRAMES or pair[1] not in V1066_FIELDS
                or pair in seen or r.get("quality") != "conditional_unapproved"
                or r.get("archive_write_authorized") is not False or r.get("aggregate_eligible") is not False
                or r.get("firmware_compatibility_proven") is not False
                or r.get("captured_identity_status") != "unapproved"
                or r.get("observed_r12") != 256 or r.get("reference_r12") != 53770):
            raise InvalidFile("Некоректний умовний запис V1066")
        seen.add(pair)
        signal_count += r["signal_id"] is not None
        candidates.append({k:r[k] for k in (
            "frame_id", "field_id", "field_key", "signal_id", "signal_key",
            "observed_at_utc", "raw_words", "candidate_value_decimal", "candidate_value_text",
            "candidate_signal_value", "quality")})
    if seen != {(f, k) for f in V1066_FRAMES for k in V1066_FIELDS} or signal_count != 64:
        raise InvalidFile("Неповний умовний пакет V1066")
    return {"format": CONDITIONAL_FORMAT, "scope": "V1066_R12_TRANSIENT",
            "rows": len(candidates), "frames": len(V1066_FRAMES), "signals": signal_count,
            "quality": "conditional_unapproved", "database_writes": 0, "import_available": False,
            "aggregate_eligible": False, "firmware_compatibility_proven": False,
            "candidates": sorted(candidates, key=lambda r:(r["observed_at_utc"],r["field_id"]))}


def signal_audit_rows(raw):
    info = inspect_jsonl(raw)
    if info["rows"] > AUDIT_MAX_ROWS:
        raise InvalidFile("Для звірки дозволено до 1000 рядків")
    expected = {}
    for number, line in enumerate(raw.decode("utf-8-sig").split("\n"), 1):
        if not line and number == info["rows"] + 1:
            continue
        item = json.loads(line, object_pairs_hook=_unique,
                          parse_float=Decimal, parse_constant=_constant)
        if set(item) != AUDIT_KEYS or item["format"] != AUDIT_FORMAT:
            raise InvalidFile(f"Рядок {number}: непідтримуваний формат звірки")
        device, signal = item["device_id"], item["signal_id"]
        if any(type(v) is not int or not 0 < v < 2**64 for v in (device, signal)):
            raise InvalidFile(f"Рядок {number}: некоректний ідентифікатор")
        stamp, value = item["observed_at_utc"], item["value_decimal"]
        if not isinstance(stamp, str) or not AUDIT_TIMESTAMP.fullmatch(stamp):
            raise InvalidFile(f"Рядок {number}: потрібен точний час UTC")
        try:
            at = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S.%fZ")
        except ValueError as exc:
            raise InvalidFile(f"Рядок {number}: некоректна дата") from exc
        if at.year < 1000:
            raise InvalidFile(f"Рядок {number}: дата поза діапазоном MySQL")
        if value is not None and (not isinstance(value, str) or not AUDIT_DECIMAL.fullmatch(value)):
            raise InvalidFile(f"Рядок {number}: потрібен десятковий рядок або null")
        key = (device, signal, at)
        if key in expected:
            raise InvalidFile(f"Рядок {number}: повторний ключ вимірювання")
        expected[key] = None if value is None else Decimal(value)
    return expected


def signal_audit_report(raw, rows):
    expected = signal_audit_rows(raw)
    keys = list(expected)
    # Single bounded query; exact primary keys only, no time-range scans.
    sql = ("SELECT device_id, signal_id, observed_at_utc, value_decimal "
           "FROM rakurs_samples WHERE (device_id,signal_id,observed_at_utc) IN ("
           + ",".join(["(%s,%s,%s)"] * len(keys)) + ")")
    actual = {}
    for item in rows(sql, tuple(value for key in keys for value in key)):
        key = (item["device_id"], item["signal_id"], item["observed_at_utc"])
        if key not in expected or key in actual:
            raise InvalidFile("Неочікуваний результат звірки")
        actual[key] = item["value_decimal"]
    matched = sum(key in actual and actual[key] == value for key, value in expected.items())
    missing = len(expected) - len(actual)
    return {"format": AUDIT_FORMAT, "scope": "numeric_signal_value_only",
            "rows": len(expected), "matched": matched, "missing": missing,
            "conflicting": len(actual) - matched, "database_writes": 0,
            "provenance_verified": False, "import_available": False}


def register(app, *, rows):
    from .auth import audit_event

    @app.get("/api/v1/jsonl-intake/<digest>/reconcile")
    def jsonl_intake_reconcile(digest):
        if g.get("rakurs_user", {}).get("role") != "admin":
            return _error("Тільки адміністратор RAKURS", 403)
        if not DIGEST.fullmatch(digest):
            return _error("Некоректний SHA-256", 400)
        try:
            root = _inbox()
            raw = _read_received(root, digest, "source.jsonl", MAX_BYTES)
            if len(raw) > MAX_BYTES or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), digest):
                return _error("Цілісність файлу не підтверджено", 422)
            if digest == V1066_DIGEST:
                return jsonify(conditional_review(raw))
            return jsonify(signal_audit_report(raw, rows))
        except FileNotFoundError:
            return _error("Файл або сховище недоступні", 404)
        except InvalidFile as exc:
            return _error(str(exc), 422)
        except Exception:
            return _error("Не вдалося виконати звірку", 503)

    @app.get("/api/v1/jsonl-intake/schema")
    def jsonl_intake_schema():
        if g.get("rakurs_user", {}).get("role") != "admin":
            return _error("Тільки адміністратор RAKURS", 403)
        try:
            report = archive_schema_report(rows)
        except Exception:
            # Do not disclose connection strings or SQL errors to the client.
            return _error("Не вдалося прочитати метадані архіву", 503)
        return jsonify(report)

    @app.get("/api/v1/jsonl-intake")
    def jsonl_intake_history():
        if g.get("rakurs_user", {}).get("role") != "admin":
            return _error("Тільки адміністратор RAKURS", 403)
        try:
            receipts = _receipts(_inbox())
        except (OSError, ValueError, KeyError, TypeError):
            return _error("Сховище приймання недоступне", 503)
        return jsonify(receipts=receipts, stage="file_intake_only")

    @app.get("/api/v1/jsonl-intake/imports")
    def file_import_history():
        if g.get("rakurs_user", {}).get("role") != "admin":
            return _error("Тільки адміністратор RAKURS", 403)
        from .file_import import connect
        try:
            db = connect()
            try:
                with db.cursor() as cur:
                    cur.execute("SELECT filename,row_count,created_utc FROM rakurs_import_batches "
                                "ORDER BY created_utc DESC LIMIT 20")
                    return jsonify(batches=[dict(filename=name, count=count, at=at.isoformat()+"Z")
                                            for name, count, at in cur.fetchall()])
            finally:
                db.close()
        except Exception:
            return _error("Історія недоступна. Перевірте налаштування імпорту MySQL", 503)

    @app.post("/api/v1/jsonl-intake/<digest>/import")
    def stored_file_import(digest):
        if g.get("rakurs_user", {}).get("role") != "admin":
            return _error("Тільки адміністратор RAKURS", 403)
        token = session.get("csrf", "")
        supplied = request.headers.get("X-CSRF-Token", "")
        if not token or not supplied.isascii() or not hmac.compare_digest(token, supplied):
            return _error("Недійсний CSRF токен", 403)
        if not DIGEST.fullmatch(digest) or request.content_length or request.get_data(cache=False):
            return _error("Потрібен SHA-256 збереженого файлу без вкладення", 400)
        from .file_import import handle_import
        try:
            root = _inbox()
            receipt = json.loads(_read_received(root, digest, "receipt.json", 4096),
                                 object_pairs_hook=_unique)
            if (not isinstance(receipt, dict) or receipt.get("sha256") != digest
                    or receipt.get("state") != "received_only"
                    or not isinstance(receipt.get("filename"), str)
                    or not receipt["filename"].lower().endswith(".jsonl")):
                return _error("Не підтверджено квитанцію файлу", 422)
            raw = _read_received(root, digest, "source.jsonl", MAX_BYTES)
            if (receipt.get("bytes") != len(raw)
                    or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), digest)):
                return _error("Збережений файл змінився. Імпорт заблоковано", 422)
            return handle_import(raw, digest, stored_name=receipt["filename"])
        except FileNotFoundError:
            return _error("Файл або квитанцію не знайдено", 404)
        except InvalidFile as exc:
            return _error(str(exc), 422)
        except (ValueError, RecursionError):
            return _error("Некоректна квитанція файлу", 422)
        except OSError:
            return _error("Сховище приймання недоступне", 503)

    @app.post("/api/v1/jsonl-intake")
    def jsonl_intake_upload():
        if g.get("rakurs_user", {}).get("role") != "admin":
            return _error("Тільки адміністратор RAKURS", 403)
        token = session.get("csrf", "")
        supplied = request.headers.get("X-CSRF-Token", "")
        if not token or not supplied or not hmac.compare_digest(token, supplied):
            return _error("Недійсний CSRF токен", 403)
        importing = request.args.get("action") == "import"
        if importing:
            if request.mimetype != "application/octet-stream":
                return _error("Очікується файл", 415)
        elif request.mimetype != "application/x-ndjson":
            return _error("Очікується application/x-ndjson", 415)
        request.max_content_length = MAX_BYTES
        if request.content_length is None:
            return _error("Потрібен Content-Length", 411)
        if not 0 < request.content_length <= MAX_BYTES:
            return _error("Файл перевищує ліміт або порожній", 413)
        expected = request.headers.get("X-File-SHA256", "")
        if not DIGEST.fullmatch(expected):
            return _error("Потрібен SHA-256", 400)
        try:
            if importing:
                from .file_import import handle_import
                raw = request.get_data(cache=False)
                if not hmac.compare_digest(expected, hashlib.sha256(raw).hexdigest()):
                    return _error("SHA-256 не збігається", 422)
                return handle_import(raw, expected)
            root = _inbox()
            name = _filename(request.headers.get("X-File-Name", ""))
            raw = request.get_data(cache=False)
            checked = inspect_jsonl(raw)
            if not hmac.compare_digest(expected, checked["sha256"]):
                return _error("SHA-256 не збігається", 422)
            receipt = dict(checked, filename=name,
                           received_at_utc=datetime.now(timezone.utc).isoformat(),
                           user_id=int(g.rakurs_user["id"]), state="received_only")
            if not _store(root, raw, receipt):
                return _error("Файл із таким SHA-256 уже прийнято", 409)
        except InvalidFile as exc:
            return _error(str(exc), 422)
        except BlockingIOError:
            return _error("Приймання зайняте, повторіть запит", 409)
        except OSError:
            return _error("Сховище приймання недоступне", 503)
        return jsonify(receipt=receipt), 201

    @app.after_request
    def jsonl_intake_audit(response):
        if request.endpoint in {"stored_file_import", "file_import_history", "jsonl_intake_upload", "jsonl_intake_history", "jsonl_intake_schema", "jsonl_intake_reconcile"}:
            response.headers["Cache-Control"] = "no-store"
            if request.method == "POST":
                status = response.status_code
                event = "jsonl_file_intake"
                if request.endpoint == "stored_file_import" or request.args.get("action") == "import":
                    event = "file_import_commit" if request.headers.get("X-Import-Confirm") else "file_import_preview"
                audit_event(event, "success" if 200 <= status < 300 else
                            "denied" if status < 500 else "error", status=status)
        return response
