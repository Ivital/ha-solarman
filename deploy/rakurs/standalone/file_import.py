"""Administrator imports into isolated InnoDB tables. Never publish as device evidence."""
import csv
import hashlib
import io
import json
import os
import re
import stat
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import pymysql
from flask import current_app, g, jsonify, request
from itsdangerous import BadData, URLSafeTimedSerializer

from .jsonl_intake import InvalidFile, inspect_jsonl, signal_audit_rows, DIGEST, MAX_BYTES
from .mysql_transport import VerifiedTLSConnection, mysql_tls_options

LIMIT = 50000
NUMBER = re.compile(r"[+-]?[0-9]{1,20}(?:[.,][0-9]{1,12})?\Z")


def spreadsheet(raw, extension):
    if extension == 'csv':
        text = raw.decode('utf-8-sig')
        dialect = csv.Sniffer().sniff(text.splitlines()[0], delimiters=',;\t')
        yield from csv.reader(io.StringIO(text, newline=''), dialect, strict=True)
        return
    if len(raw) > 5 * 1024**2:
        raise InvalidFile("Ліміт XLSX — 5 МіБ")
    with ZipFile(io.BytesIO(raw)) as archive:
        parts = archive.infolist()
        if len(parts) > 150 or sum(p.file_size for p in parts) > 16 * 1024**2:
            raise InvalidFile("Завелика розпакована книга")
        if any(p.filename.lower().endswith('.bin') for p in parts):
            raise InvalidFile("Макроси заборонені")
    import openpyxl
    if not openpyxl.DEFUSEDXML:
        raise RuntimeError("XML protection unavailable")
    book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, keep_links=False)
    try:
        if len(book.sheetnames) != 1 or len(book.worksheets) != 1:
            raise InvalidFile("Залиште один аркуш даних")
        sheet = book.active
        if (sheet.max_column or 0) > 256 or (sheet.max_row or 0) > LIMIT + 1:
            raise InvalidFile("Забагато рядків або стовпців")
        sheet.reset_dimensions()
        for cells in sheet.rows:
            if any(c.data_type in ('f', 'e') for c in cells):
                raise InvalidFile("Замість формул і помилок потрібні значення")
            yield [c.value for c in cells]
    finally:
        book.close()


def timestamp(value, zone):
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).strip().replace('/', '-'))
        except ValueError:
            dt = datetime.strptime(str(value).strip(), '%d.%m.%Y %H:%M:%S')
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=zone)
        if dt.utcoffset() != dt.replace(fold=1).utcoffset():
            raise InvalidFile("Неоднозначний або пропущений час переходу. Вкажіть UTC зі зміщенням")
    dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    if dt.year < 1000:
        raise ValueError
    return dt


def table_rows(raw, extension, device, column, zone):
    if device not in ('1', '2') or zone not in ('UTC', 'Europe/Kyiv'):
        raise InvalidFile("Виберіть інвертор і часовий пояс")
    index = int(column) - 1
    rows = spreadsheet(raw, extension)
    headers = [str(v or '').strip() for v in next(rows, [])]
    if not 2 <= len(headers) <= 256 or not 0 <= index < len(headers):
        raise InvalidFile("Перевірте номер стовпця часу та кількість стовпців (2–256)")
    if len(set(headers)) != len(headers) or any(not h or len(h) > 190 for h in headers):
        raise InvalidFile("Потрібні унікальні непорожні заголовки до 190 символів")
    tz = ZoneInfo(zone)
    for line, row in enumerate(rows, 2):
        if line > LIMIT + 1 or len(row) > len(headers) or (extension == 'csv' and len(row) != len(headers)):
            raise InvalidFile(f"Рядок {line} — перевірте розмір таблиці")
        if not any(v is not None and str(v).strip() for v in row):
            continue
        try:
            at = timestamp(row[index], tz)
        except (IndexError, ValueError, OverflowError) as exc:
            raise InvalidFile(f"Рядок {line} — перевірте час у стовпці «{headers[index]}»") from exc
        for i, cell in enumerate(row):
            if i == index or cell is None or not str(cell).strip():
                continue
            yield line, int(device), at, headers[i], str(cell).strip(), None


def archive_rows(raw):
    if inspect_jsonl(raw)['rows'] > LIMIT:
        raise InvalidFile("Забагато записів JSONL")
    lines = raw.decode('utf-8-sig').split('\n')
    if 'format' in json.loads(lines[0]):
        for n, ((device, signal, at), value) in enumerate(signal_audit_rows(raw).items(), 1):
            if value is None:
                raise InvalidFile(f"Рядок {n} — відсутнє значення")
            yield n, device, at, f"signal:{signal}", format(value, 'f'), None
        return
    for n, line in enumerate(lines, 1):
        if not line:
            continue
        r = json.loads(line)
        try:
            ids = [r[k] for k in ('device', 'field_id', 'frame_id', 'poll_id')]
            words = r['raw_words']
            if (any(type(i) is not int or not 0 < i < 2**64 for i in ids)
                    or not DIGEST.fullmatch(r['mapping_revision'])
                    or not isinstance(words, list) or not 1 <= len(words) <= 125
                    or any(type(w) is not int or not 0 <= w <= 65535 for w in words)
                    or (r['value'] is None) == (r['text_value'] is None)):
                raise ValueError
            at = datetime.strptime(r['at'], '%Y-%m-%d %H:%M:%S.%f')
            value = r['text_value'] if r['value'] is None else r['value']
            if not isinstance(value, str) or (r['value'] is not None and not NUMBER.fullmatch(value)):
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidFile(f"Рядок {n} — очікується пакет архіву RAKURS або rakurs.signal-audit.v1") from exc
        yield n, ids[0], at, f"field:{ids[1]}", value, line


def parse(raw, ext, options):
    records = {}
    source = 'archive' if ext == 'jsonl' else 'export'
    stream = archive_rows(raw) if ext == 'jsonl' else table_rows(raw, ext, *options)
    for line, device, at, name, value, original in stream:
        if device not in (1, 2) or not value or len(value) > 512 or at.year < 1000:
            raise InvalidFile(f"Рядок {line} — перевірте інвертор, час і значення")
        if len(records) >= LIMIT:
            raise InvalidFile("Ліміт — 50 000 вимірювань. Розділіть файл")
        key = hashlib.sha256(json.dumps([source, device, at.isoformat(), name]).encode()).hexdigest()
        if key in records:
            raise InvalidFile(f"Рядок {line} — повтор вимірювання «{name}»")
        numeric = Decimal(value.replace(',', '.')) if NUMBER.fullmatch(value) else None
        if original and json.loads(original)['text_value'] is not None:
            numeric = None
        fingerprint = hashlib.sha256((original or value).encode()).hexdigest()
        records[key] = (fingerprint, source, device, at, name, value, numeric, original, line)
    if not records:
        raise InvalidFile("Немає вимірювань для імпорту")
    return records


def connect():
    path = Path(os.environ.get('RAKURS_IMPORT_PASSWORD_FILE', '/etc/rakurs/import_password'))
    meta = path.lstat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid() or meta.st_mode & 0o077:
        raise PermissionError
    password = path.read_text().rstrip('\r\n')
    if not password:
        raise PermissionError
    return VerifiedTLSConnection(host='192.168.5.30', port=3306, database='rakurs',
                                 user='rakurs_import', password=password, charset='utf8mb4',
                                 autocommit=False, connect_timeout=4, read_timeout=10,
                                 write_timeout=10, **mysql_tls_options(require_verified=True))


def persist(db, records, digest, filename, settings, uid, token, signer):
    keys = sorted(records)
    with db.cursor() as cur:
        cur.execute("SELECT row_count FROM rakurs_import_batches WHERE sha256=%s", (digest,))
        if cur.fetchone():
            raise InvalidFile("Цей файл уже імпортовано")
        present = {}
        for start in range(0, len(keys), 1000):
            chunk = keys[start:start+1000]
            cur.execute("SELECT sample_key, fingerprint FROM rakurs_import_values WHERE sample_key IN ("
                        + ','.join(['%s'] * len(chunk)) + ')', tuple(chunk))
            present.update(cur.fetchall())
        new = [k for k in keys if k not in present]
        conflicts = sum(records[k][0] != v for k, v in present.items())
        times = [r[3] for r in records.values()]
        summary = dict(total=len(keys), new=len(new), duplicates=len(present)-conflicts,
                       conflicts=conflicts, first=min(times).isoformat()+'Z', last=max(times).isoformat()+'Z',
                       devices=sorted({r[2] for r in records.values()}),
                       examples=[[r[2], r[3].isoformat()+'Z', r[4], r[5]]
                                 for r in list(records.values())[:4]])
        plan = [uid, digest, filename, settings, hashlib.sha256(''.join(new).encode()).hexdigest()]
        if not token:
            if new and not conflicts:
                summary['token'] = signer.dumps(plan)
            return summary
        if conflicts or not new or signer.loads(token, max_age=600) != plan:
            raise InvalidFile("План змінився. Повторіть перевірку")
        cur.execute("INSERT INTO rakurs_import_batches "
                    "(sha256,filename,options_json,user_id,row_count,created_utc) "
                    "VALUES (%s,%s,%s,%s,%s,UTC_TIMESTAMP(6))",
                    (digest, filename, json.dumps(settings), uid, len(new)))
        cur.executemany("INSERT INTO rakurs_import_values "
                        "(sample_key,batch_sha256,fingerprint,source_kind,device_id,observed_at_utc,"
                        "metric,value_text,value_decimal,original_json,source_row) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        [(k, digest, *records[k]) for k in new])
        if cur.rowcount != len(new):
            raise RuntimeError("Incomplete import")
        db.commit()
        return dict(summary, written=len(new))


def handle_import(raw, digest, *, stored_name=None):
    name = stored_name
    if name is None:
        from urllib.parse import unquote
        try:
            name = unquote(request.headers.get('X-Import-Name', ''), errors='strict')
        except UnicodeError as exc:
            raise InvalidFile("Некоректна назва файлу") from exc
    ext = name.rsplit('.', 1)[-1].lower()
    if (ext not in ('csv', 'xlsx', 'jsonl') or '.' not in name or len(name) > 200
            or re.search(r'[\\/\x00-\x1f\x7f]', name) or not 0 < len(raw) <= MAX_BYTES):
        raise InvalidFile("Потрібен файл CSV, XLSX або JSONL")
    settings = (['stored-jsonl'] if stored_name is not None else
                [request.headers.get('X-Import-'+k, '') for k in ('Device', 'Column', 'Zone')])
    try:
        records = parse(raw, ext, settings)
    except InvalidFile:
        raise
    except ImportError:
        return jsonify(error="На сервері не встановлено підтримку XLSX"), 503
    except Exception as exc:
        raise InvalidFile("Перевірте кодування UTF-8, заголовки та формат файлу") from exc
    signer = URLSafeTimedSerializer(current_app.secret_key, salt='rakurs-import-v1')
    token = request.headers.get('X-Import-Confirm', '')
    try:
        db = connect()
        try:
            return jsonify(persist(db, records, digest, name, settings, int(g.rakurs_user['id']), token, signer))
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    except BadData:
        return jsonify(error="Підтвердження недійсне або застаріло. Повторіть перевірку"), 409
    except pymysql.IntegrityError:
        return jsonify(error="Конфлікт імпорту. Повторіть перевірку"), 409
    except InvalidFile:
        raise
    except Exception:
        return jsonify(error="Перевірте доступ до таблиць імпорту MySQL та історію імпорту"), 503
