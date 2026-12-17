"""No production secrets, SQL server, or hardware required."""
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import io
import json
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'deploy/rakurs'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import rakurs_import_replay as replay
from standalone.verified_decode import rule_revision

AT = datetime(2026, 12, 9, 10, 0, 0, 12)
IDENTITY = {str(address): address for address in replay.retro.IDENTITY_ADDRESSES}
RULE = dict(mode='numeric', signed=False, scale='1')
REV = rule_revision(RULE, IDENTITY, 'fixture', 3, 100, 1)
FRAME = dict(device_id=1, serial_number='fixture', frame_id=101, poll_id=99,
             slave_id=1, captured_at_utc=AT, at=AT, start_address=100, words=[730],
             quality='good', status='ok', ingest_source='rakurs_poll_worker', function_code=3)
BINDING = dict(device_id=1, field_id=7, field_unit='W', signal_id=2, signal_unit='kW',
               signal_key='pv_power', function_code=3, start_address=100, word_count=1,
               rule_json=RULE, mapping_revision=REV, serial_number='fixture', identity_words_json=IDENTITY)
ROW = dict(device=1, field_id=7, signal_id=2, signal_key='pv_power', mapping_revision=REV,
           at=str(AT), poll_id=99, frame_id=101, raw_words=[730], value='730',
           text_value=None, signal_value='0.73', policy='bracket_good_vacant',
           proof={'policy': replay.retro.POLICY})
VALUE = dict(value_decimal=Decimal('730'), value_text=None, state='good', words=[730], mapping_revision=REV)
DIGEST = 'a'*64
PENDING = [(FRAME, [(BINDING, VALUE)], ROW['proof'])]


class ReplayTests(unittest.TestCase):
    def setUp(self):
        printer = patch('builtins.print')
        printer.start()
        self.addCleanup(printer.stop)

    def test_default_audit(self):
        raw = json.dumps(ROW).encode()
        digest = replay.sha256(raw).hexdigest()
        stream = MagicMock(buffer=io.BytesIO(b'["vacant"]\n' + raw))
        with patch.object(sys, 'argv', ['tool', 'audit', digest]), patch.object(sys, 'stdin', stream), \
             patch.object(replay.worker, 'connect') as connect, patch.object(replay, 'run') as run:
            replay.main()
            run.assert_called_once_with(connect.return_value, digest, [ROW], ['vacant'], None)

    def test_affected_days_are_dynamic_deduplicated_and_kyiv_local(self):
        rows = [dict(ROW, at=t) for t in (
            '2025-01-02 21:58:00', '2025-01-02 22:03:00',
            '2025-07-03 20:55:00', '2025-07-03 21:05:00.000001',
            '2025-10-26 00:15:00')]
        self.assertEqual(replay.affected_days(rows + rows), [
            '2025-01-02', '2025-01-03', '2025-07-03',
            '2025-07-04', '2025-10-26'])
        with self.assertRaisesRegex(ValueError, 'FUTURE_LOCAL_DAY'):
            replay.affected_days([dict(ROW, at='2099-01-01 12:00:00')])

    def test_verify_emits_dates_only_after_success(self):
        raw = json.dumps(dict(ROW, at='2025-01-02 21:58:00')).encode()
        digest = replay.sha256(raw).hexdigest()
        for states in (b'["present"]', b'["vacant"]'):
            stream = MagicMock(buffer=io.BytesIO(states + b'\n' + raw))
            with patch.object(sys, 'argv', ['tool', 'verify', digest]), \
                 patch.object(sys, 'stdin', stream), patch.object(replay.worker, 'connect'), \
                 patch.object(replay, 'run') as run, patch('builtins.print') as printer:
                if states == b'["present"]':
                    replay.main()
                    run.assert_called_once()
                    printer.assert_any_call('AFFECTED_DAYS=["2025-01-02","2025-01-03"]')
                else:
                    with self.assertRaisesRegex(ValueError, 'READBACK_INCOMPLETE'):
                        replay.main()
                    run.assert_not_called()
                    self.assertFalse(any('AFFECTED_DAYS=' in str(c) for c in printer.call_args_list))

    def test_direct_grants(self):
        cur = MagicMock()
        cur.fetchall.return_value = [{'g':'GRANT SELECT, INSERT ON `rakurs`.`rakurs_samples` TO user'}]
        missing = replay.missing_grants(cur)
        self.assertEqual(len(missing), 3)
        self.assertNotIn('rakurs_samples', missing)

    def test_hash_duplicate_and_policy(self):
        raw = json.dumps(ROW).encode()
        self.assertEqual(replay.packet(raw, replay.sha256(raw).hexdigest())[0], [ROW])
        for payload in (raw+b'\n'+raw, json.dumps(dict(ROW, policy='external')).encode()):
            with self.assertRaises(ValueError):
                replay.packet(payload, replay.sha256(payload).hexdigest())
        with self.assertRaises(ValueError):
            replay.packet(raw, DIGEST)

    def test_v1062_scope_is_exact_and_cannot_mix_policies(self):
        rows=[dict(ROW, field_id=i+1, signal_id=i+1 if i<332 else None,
                   frame_id=100+i%36, proof={'policy':replay.retro.V1062_POLICY})
              for i in range(350)]
        scope=[{k:r[k] for k in replay.V1062_KEYS} for r in rows]
        digest=replay.sha256(replay.canonical(scope).encode()).hexdigest()
        def check(data):
            raw=('\n'.join(replay.canonical(r) for r in data)).encode()
            return replay.packet(raw,replay.sha256(raw).hexdigest())[0]
        # An arbitrary packet cannot gain the extended policy.
        with self.assertRaisesRegex(ValueError,'V1062_SCOPE_MISMATCH'):
            check(rows)
        with patch.object(replay,'V1062_SCOPE_SHA256',digest):
            self.assertEqual(check(rows),rows)
            for changed in (rows[:-1], [dict(rows[0],value='731')]+rows[1:]):
                with self.assertRaisesRegex(ValueError,'V1062_SCOPE_MISMATCH'):
                    check(changed)
            with self.assertRaisesRegex(ValueError,'UNSUPPORTED_POLICY'):
                check([dict(rows[0],proof={'policy':replay.retro.POLICY})]+rows[1:])

    def test_v1062_extended_proof_preserves_default_limit(self):
        timeline=object.__new__(replay.bulk.Timeline)
        expected={int(k):v for k,v in IDENTITY.items()}
        target=dict(FRAME,transport='gateway',start_address=0,words=list(range(21)))
        def build(before,after):
            timeline.sources={}
            rows=[]
            for offset,fid,poll in ((-before,1000,98),(after,1001,100)):
                at=AT+timedelta(seconds=offset)
                timeline.sources[fid]=dict(target,captured_at_utc=at,frame_id=fid,poll_id=poll)
                rows.append(dict(frame_id=fid,poll_id=poll,observed_at_utc=at))
            timeline.rows={addr:rows for addr in expected}
            timeline.times={addr:[r['observed_at_utc'] for r in rows] for addr in expected}
        build(400,300)
        self.assertIsNone(replay.independent_brackets(timeline,target,expected))
        identity,proof=replay.independent_brackets(timeline,target,expected,policy=replay.retro.V1062_POLICY)
        self.assertEqual(identity,IDENTITY)
        self.assertEqual(proof['policy'],replay.retro.V1062_POLICY)
        self.assertEqual(proof['span_seconds'],700)
        build(600,300)
        self.assertIsNotNone(replay.independent_brackets(timeline,target,expected,policy=replay.retro.V1062_POLICY))
        build(601,300)
        self.assertIsNone(replay.independent_brackets(timeline,target,expected,policy=replay.retro.V1062_POLICY))
        build(400,300)
        timeline.sources[1001]['words']=[0]*21
        with self.assertRaisesRegex(ValueError,'NEIGHBOR_CONFLICT'):
            replay.independent_brackets(timeline,target,expected,policy=replay.retro.V1062_POLICY)

    def test_v1064_exact_scope_excludes_unknown_profile_frames(self):
        frames=list(sorted(replay.V1064_STARTUP))+list(sorted(replay.V1064_TRANSITION))
        ids=[frames[i%4] for i in range(14)]+[frames[4+i%5] for i in range(67)]
        rows=[dict(ROW, field_id=i+1, signal_id=i+1 if i<77 else None,
                   frame_id=fid, proof={'policy':replay.V1064_POLICY})
              for i,fid in enumerate(ids)]
        scope=[{k:r[k] for k in replay.V1064_KEYS} for r in rows]
        digest=replay.sha256(replay.canonical(scope).encode()).hexdigest()
        def check(data):
            raw=chr(10).join(replay.canonical(r) for r in data).encode()
            return replay.packet(raw,replay.sha256(raw).hexdigest())[0]
        with self.assertRaisesRegex(ValueError,'V1064_SCOPE_MISMATCH'):
            check(rows)
        with patch.object(replay,'V1064_SCOPE_SHA256',digest):
            self.assertEqual(check(rows),rows)
            for changed in (rows[:-1], [dict(rows[0],frame_id=1271477)]+rows[1:],
                            [dict(rows[0],mapping_revision='b'*64)]+rows[1:]):
                with self.assertRaisesRegex(ValueError,'V1064_SCOPE_MISMATCH'):
                    check(changed)

    def test_v1064_firmware_transition_proof(self):
        timeline=object.__new__(replay.bulk.Timeline)
        target=dict(FRAME,frame_id=1335288,transport='gateway',start_address=0,
                    words=list(range(21)))
        expected={int(k):v for k,v in IDENTITY.items()}
        expected[15]=4486
        def build(items):
            timeline.sources={}
            rows=[]
            for offset,fid,poll,value in items:
                at=AT+timedelta(seconds=offset)
                words=list(range(21));words[15]=value
                timeline.sources[fid]=dict(target,frame_id=fid,poll_id=poll,
                                           captured_at_utc=at,words=words)
                rows.append(dict(frame_id=fid,poll_id=poll,observed_at_utc=at))
            timeline.rows={addr:rows for addr in expected}
            timeline.times={addr:[r['observed_at_utc'] for r in rows] for addr in expected}
        build([(-650,1000,97,4485),(5,1001,100,4486)])
        cur=MagicMock()
        ident,prior,proof=replay.firmware_proof(cur,timeline,target,expected)
        self.assertEqual((prior['15'],ident['15']),(4485,4486))
        self.assertEqual(proof['captured_identity_status'],'not_established')
        self.assertEqual(proof['mapping_revision_role'],'after_profile_decoding_reference_only')
        self.assertEqual(proof['span_seconds'],655)
        build([(-650,1000,97,4485),(5,1001,100,256)])
        with self.assertRaisesRegex(ValueError,'V1064_AFTER_PROFILE'):
            replay.firmware_proof(cur,timeline,target,expected)
        build([(-900,1000,97,4485),(5,1001,100,4486)])
        with self.assertRaisesRegex(ValueError,'V1064_TRANSITION_BOUNDS'):
            replay.firmware_proof(cur,timeline,target,expected)
        target['frame_id']=247
        build([(5,1001,100,4486)])
        cur.fetchone.return_value=None
        ident,prior,proof=replay.firmware_proof(cur,timeline,target,expected)
        self.assertEqual(prior,{})
        self.assertEqual(proof['mode'],'startup_future_only')
        cur.fetchone.return_value={'frame_id':12}
        with self.assertRaisesRegex(ValueError,'V1064_STARTUP_PRIOR_IDENTITY'):
            replay.firmware_proof(cur,timeline,target,expected)
        cur.fetchone.return_value=None
        build([(7,1001,100,4486)])
        with self.assertRaisesRegex(ValueError,'V1064_STARTUP_AGE'):
            replay.firmware_proof(cur,timeline,target,expected)

    def test_real_decode_checks_words_units_and_revision(self):
        self.assertEqual(replay.verified_value(ROW, BINDING, FRAME, IDENTITY), VALUE)
        for change in [dict(signal_value='730'), dict(value='0'), dict(raw_words=[731]),
                       dict(mapping_revision='b'*64), dict(signal_key='grid_power')]:
            with self.assertRaises(ValueError):
                replay.verified_value(dict(ROW, **change), BINDING, FRAME, IDENTITY)

    def test_readback_requires_all_layers(self):
        field = (1, 7, AT, Decimal('730'), None, '[730]', 'good', replay.SOURCE)
        ev = (1, 7, AT, 101, 99, 2, REV)
        signal = (1, 2, AT, Decimal('.730'), 'good', replay.SOURCE)
        proof = (101, 7, 1, 99, AT, REV, replay.retro.POLICY, json.dumps(ROW['proof']))
        for rows, expected in [
            ([[], [], [], []], 'vacant'),
            ([[field], [ev], [signal], [proof]], 'present'),
            ([[field], [ev], [], [proof]], 'conflict'),
            ([[field], [], [signal], []], 'conflict'),
            ([[], [], [signal], []], 'conflict'),
            ([[], [], [], [proof]], 'conflict'),
            ([[field], [ev], [signal], [(*proof[:-1], '{}')]], 'conflict'),
        ]:
            cur = MagicMock()
            cur.fetchall.side_effect = rows
            self.assertEqual(replay.occupancy(cur, [ROW]), [expected])

    def test_independent_identity_frames(self):
        timeline = object.__new__(replay.bulk.Timeline)
        expected = {int(k): v for k, v in IDENTITY.items()}
        target = dict(FRAME, transport='gateway', start_address=0, words=list(range(21)))
        rows = []
        timeline.sources = {}
        for offset in (-302, -300, 0, 300, 302):
            at = AT + timedelta(seconds=offset)
            fid = 1000 + offset if offset else target['frame_id']
            poll = 98 if offset < 0 else 100 if offset > 0 else 99
            timeline.sources[fid] = dict(target, captured_at_utc=at, frame_id=fid, poll_id=poll)
            rows.append(dict(frame_id=fid, poll_id=poll, observed_at_utc=at))
        timeline.rows = {addr: rows for addr in expected}
        timeline.times = {addr: [r['observed_at_utc'] for r in rows] for addr in expected}
        self.assertIsNone(timeline.brackets(target, expected))
        identity, proof = replay.independent_brackets(timeline, target, expected)
        self.assertEqual(identity, IDENTITY)
        self.assertEqual(proof['span_seconds'], 600)
        for source in proof['sources']:
            self.assertEqual(source['before']['frame_id'], 700)
            self.assertEqual(source['after']['frame_id'], 1300)
        timeline.sources[1300]['words'] = [0] * 21
        with self.assertRaisesRegex(ValueError, 'NEIGHBOR_CONFLICT'):
            replay.independent_brackets(timeline, target, expected)
        timeline.sources[1300]['words'] = target['words']
        timeline.sources[101]['words'] = [0] * 21
        with self.assertRaisesRegex(ValueError, 'IDENTITY_CONFLICT'):
            replay.independent_brackets(timeline, target, expected)
        timeline.sources[101]['words'] = target['words']
        timeline.rows[3] = rows[:3] + rows[4:]
        timeline.times[3] = [r['observed_at_utc'] for r in timeline.rows[3]]
        self.assertIsNone(replay.independent_brackets(timeline, target, expected))
        timeline.rows[3] = rows[:3]
        timeline.times[3] = timeline.times[3][:3]
        with self.assertRaisesRegex(ValueError, 'MISSING_NEIGHBOR'):
            replay.independent_brackets(timeline, target, expected)

    def test_timeline_and_frame_proof(self):
        cur = MagicMock()
        cur.fetchone.return_value = {'last_poll_id':100}
        with patch.object(replay.worker, 'verified_frame', return_value=FRAME), \
             patch.object(replay.bulk, 'Timeline') as cls, \
             patch.object(replay, 'independent_brackets') as brackets:
            cls.return_value.strict.return_value = {}
            brackets.return_value = (IDENTITY, ROW['proof'])
            for state in ('vacant','present'):
                cur.fetchall.side_effect = [[FRAME], [BINDING]]
                self.assertEqual(replay.prepare(cur, [ROW], [state]), PENDING if state == 'vacant' else [])
            brackets.return_value = None
            cur.fetchall.side_effect = [[FRAME], [BINDING]]
            with self.assertRaisesRegex(ValueError, 'BRACKETS_REJECTED'):
                replay.prepare(cur, [ROW], ['vacant'])

    def test_read_only_plan_and_stale_plan(self):
        db = MagicMock()
        with patch.object(replay, 'prepare', return_value=PENDING), patch.object(replay,'commit_packet') as writer:
            replay.run(db, DIGEST, [ROW], ['vacant'])
            with self.assertRaisesRegex(ValueError, 'PLAN_CHANGED'):
                replay.run(db, DIGEST, [ROW], ['vacant'], 'b'*64)
            with self.assertRaisesRegex(ValueError, 'OCCUPIED'):
                replay.run(db, DIGEST, [ROW], ['conflict'], 'c'*64)
            writer.assert_not_called()
            db.commit.assert_not_called()

    @patch.object(replay, 'missing_grants', return_value=[])
    def test_atomic_provenance_and_rollback(self, grants):
        approval = replay.sha256(replay.canonical([DIGEST, ['vacant']]).encode()).hexdigest()
        for rowcount in (0, 1):
            db = MagicMock()
            cur = db.cursor.return_value.__enter__.return_value
            cur.fetchone.return_value = {'last_poll_id':100}
            cur.fetchall.return_value = [BINDING]
            cur.rowcount = rowcount
            with patch.object(replay, 'prepare', return_value=PENDING), \
                 patch.object(replay, 'write_decoded_frame', return_value=1):
                if rowcount:
                    replay.run(db, DIGEST, [ROW], ['vacant'], approval)
                    db.commit.assert_called_once()
                    proof = json.loads(cur.executemany.call_args.args[1][0][-1])
                    self.assertEqual(proof['import_batch_sha256'], DIGEST)
                else:
                    with self.assertRaisesRegex(ValueError, 'INCOMPLETE_PROVENANCE'):
                        replay.run(db, DIGEST, [ROW], ['vacant'], approval)
                    db.commit.assert_not_called()
                    db.rollback.assert_called_once()
