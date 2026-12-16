"""Exercise the authenticated import contract with a transactional SQL test double."""
import hashlib
import io
import json
import sqlite3
import unittest
from decimal import Decimal
from unittest.mock import patch

from flask import Flask, g

from deploy.rakurs.standalone import file_import as imp, jsonl_intake as intake

CSV = 'Time;Power (kW);Status\n2026-12-06 13:00:00;0,000;OK\n'.encode()
OPTIONS = ['1', '1', 'Europe/Kyiv']


class Cursor(sqlite3.Cursor):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def execute(self, sql, params=()):
        return super().execute(sql.replace('%s', '?').replace('UTC_TIMESTAMP(6)', 'CURRENT_TIMESTAMP'), params)

    def executemany(self, sql, params):
        return super().executemany(sql.replace('%s', '?'), [
            tuple(str(v) if isinstance(v, Decimal) else v for v in row) for row in params])


class DB(sqlite3.Connection):
    def cursor(self):
        return super().cursor(Cursor)

    def close(self):
        pass


def setup_app():
    db = sqlite3.connect(':memory:', factory=DB, check_same_thread=False, detect_types=sqlite3.PARSE_DECLTYPES)
    db.executescript("""
        CREATE TABLE rakurs_import_batches(sha256 PRIMARY KEY, filename, options_json,
            user_id, row_count, created_utc timestamp);
        CREATE TABLE rakurs_import_values(sample_key PRIMARY KEY,batch_sha256,fingerprint,
            source_kind,device_id,observed_at_utc,metric,value_text,value_decimal,original_json,source_row);
    """)
    app = Flask(__name__)
    app.config.update(SECRET_KEY='test', TESTING=True, ROLE='admin', MAX_CONTENT_LENGTH=65536)

    @app.before_request
    def user():
        g.rakurs_user = dict(id=1, role=app.config['ROLE'])

    intake.register(app, rows=None)
    return app, db


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.app, self.db = setup_app()
        self.addCleanup(sqlite3.Connection.close, self.db)
        connect = patch.object(imp, 'connect', return_value=self.db)
        connect.start()
        self.addCleanup(connect.stop)
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session['csrf'] = 'csrf'

    def send(self, raw=CSV, token='', **extra):
        headers = {'X-CSRF-Token': 'csrf', 'X-Import-Name': 'test.csv',
                   'X-Import-Device': '1', 'X-Import-Column': '1', 'X-Import-Zone': 'Europe/Kyiv',
                   'X-File-SHA256': hashlib.sha256(raw).hexdigest(), 'X-Import-Confirm': token}
        headers.update(extra)
        return self.client.post('/api/v1/jsonl-intake?action=import', data=raw,
                                content_type='application/octet-stream', headers=headers)

    def count(self):
        return self.db.execute('SELECT COUNT(*) FROM rakurs_import_values').fetchone()[0]

    def test_preview_confirmation_replay_and_conflict(self):
        preview = self.send().json
        self.assertEqual(preview['first'], '2026-12-06T11:00:00Z')
        self.assertEqual(preview['new'], 2)
        self.assertEqual(self.count(), 0)
        token = preview['token']
        self.assertEqual(self.send(token=token, **{'X-Import-Device': '2'}).status_code, 422)
        self.assertEqual(self.send(token=token+'x').status_code, 409)
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.send(token=token).json['written'], 2)
        self.assertEqual(self.send(token=token).status_code, 422)
        r = self.send(CSV.replace(b'OK', b'OFF')).json
        self.assertEqual((r['duplicates'], r['conflicts']), (1, 1))
        self.assertNotIn('token', r)
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.client.get('/api/v1/jsonl-intake/imports').json['batches'][0]['count'], 2)

    def test_rollback(self):
        self.db.execute("CREATE TRIGGER fail BEFORE INSERT ON rakurs_import_values "
                        "BEGIN SELECT RAISE(ABORT, 'fail'); END")
        self.assertEqual(self.send(token=self.send().json['token']).status_code, 503)
        self.assertEqual(self.db.execute('SELECT count(*) FROM rakurs_import_batches').fetchone()[0], 0)

    def test_access(self):
        self.assertEqual(self.send(**{'X-CSRF-Token': ''}).status_code, 403)
        self.assertEqual(self.send(**{'X-File-SHA256': '0'*64}).status_code, 422)
        self.app.config['ROLE'] = 'viewer'
        self.assertEqual(self.send().status_code, 403)
        self.assertEqual(self.client.get('/api/v1/jsonl-intake/imports').status_code, 403)

    def test_bad_csv(self):
        for data in (CSV + CSV.splitlines(True)[1], CSV.replace(b'13:00:00', b'25:00:00'),
                     CSV.replace(b'2026-12-06 13', b'2026-10-25 03'), b'wrong'):
            self.assertEqual(self.send(data).status_code, 422)

    def test_xlsx(self):
        import openpyxl
        book = openpyxl.Workbook()
        book.active.append(['Time', 'PV (W)'])
        book.active.append([imp.datetime(2026, 12, 6, 13), 0])
        buf = io.BytesIO()
        book.save(buf)
        rows = imp.parse(buf.getvalue(), 'xlsx', OPTIONS)
        self.assertEqual(next(iter(rows.values()))[6], Decimal('0'))
        book.active['B2'] = '=1+1'
        buf = io.BytesIO()
        book.save(buf)
        with self.assertRaises(imp.InvalidFile):
            imp.parse(buf.getvalue(), 'xlsx', OPTIONS)

    def test_archive(self):
        data = json.dumps(dict(device=1, frame_id=42, poll_id=41, field_id=2,
                               mapping_revision='a'*64, raw_words=[0], value=None,
                               text_value='0000', at='2026-12-06 11:00:00.000123')).encode()
        headers = {'X-Import-Name': 'archive.jsonl'}
        token = self.send(data, **headers).json['token']
        self.assertEqual(self.send(data, token, **headers).json['written'], 1)
        self.assertEqual(self.db.execute('SELECT value_text,value_decimal FROM rakurs_import_values').fetchone(),
                         ('0000', None))

    def stored(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        import os
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, RAKURS_JSONL_INBOX=temp.name)
        env.start()
        self.addCleanup(env.stop)
        data = json.dumps(dict(device=2, frame_id=42, poll_id=41, field_id=2,
                               mapping_revision='b'*64, raw_words=[9], value='9',
                               text_value=None, at='2026-12-06 11:00:00.000123')).encode()
        digest = hashlib.sha256(data).hexdigest()
        response = self.client.post('/api/v1/jsonl-intake', data=data, content_type='application/x-ndjson',
                                    headers={'X-CSRF-Token':'csrf', 'X-File-SHA256':digest,
                                             'X-File-Name':'fixture.jsonl'})
        self.assertEqual(response.status_code, 201)
        return '/api/v1/jsonl-intake/'+digest+'/import', Path(temp.name)/digest, data

    def test_from_storage(self):
        url, folder, data = self.stored()
        headers = {'X-CSRF-Token':'csrf', 'X-Import-Name':'spoof.csv'}
        preview = self.client.post(url, headers=headers)
        self.assertEqual(preview.json['new'], 1)
        self.assertEqual(preview.headers['Cache-Control'], 'no-store')
        self.assertEqual(self.count(), 0)
        headers['X-Import-Confirm'] = preview.json['token']
        self.assertEqual(self.send(data, preview.json['token'], **{'X-Import-Name':'fixture.jsonl'}).status_code, 422)
        self.assertEqual(self.client.post(url, headers=headers).json['written'], 1)
        self.assertEqual(self.client.post(url, headers=headers).status_code, 422)
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.db.execute('SELECT filename FROM rakurs_import_batches').fetchone()[0], 'fixture.jsonl')
        self.assertEqual((folder/'source.jsonl').read_bytes(), data)

    def test_storage_integrity_before_commit(self):
        url, folder, data = self.stored()
        headers = {'X-CSRF-Token':'csrf'}
        headers['X-Import-Confirm'] = self.client.post(url, headers=headers).json['token']
        (folder/'source.jsonl').write_bytes(data.replace(b'42', b'43'))
        self.assertEqual(self.client.post(url, headers=headers).status_code, 422)
        (folder/'source.jsonl').write_bytes(data)
        (folder/'receipt.json').write_text('{}')
        self.assertEqual(self.client.post(url, headers=headers).status_code, 422)
        self.assertEqual(self.count(), 0)

    def test_storage_auth_and_missing(self):
        url, folder, data = self.stored()
        headers = {'X-CSRF-Token':'csrf'}
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertEqual(self.client.post(url, headers=headers, data=data).status_code, 400)
        (folder/'source.jsonl').unlink()
        self.assertEqual(self.client.post(url, headers=headers).status_code, 404)
        self.app.config['ROLE'] = 'viewer'
        self.assertEqual(self.client.post(url, headers=headers).status_code, 403)
