"""Offline verified archive recovery. No HTTP write route or device access."""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import sys
import stat
import re
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from standalone import historical_bulk as bulk, historical_replay as replay
from standalone import historical_identity_replay as retro, decoder_worker as worker
from standalone.verified_decode import (SOURCE, approved_identity_variants, dashboard_value,
                                        decode_binding, parse_json, write_decoded_frame)

LIMIT = 20 * 1024 * 1024
ZONE = ZoneInfo('Europe/Kyiv')
BINDINGS = replay.BINDINGS_SQL.replace('SELECT b.*,', 'SELECT b.*,s.signal_key,')
V1062_MANIFEST_SHA256 = 'c4f443bf4a8e3f97719177a8b776dd56629b0a0db14f593b6ec18b301dc70395'
V1062_SCOPE_SHA256 = 'bdb6b40b0665842f987a2709d34685a9415b0a9d11ec3ffd7e1976bb6c380ddc'
V1062_KEYS = ('device','field_id','signal_id','signal_key','mapping_revision','at',
              'poll_id','frame_id','raw_words','value','text_value','signal_value')
# Only the reviewed nine physical frames. Reference revision is the actual
# rule/profile used for decoding, not a claim of firmware at capture time.
V1064_POLICY = 'historical_firmware_equivalent_v1064'
V1064_SCOPE_SHA256 = '574ec28a1d97e4f8dd27ece15b67cb1d6d29348efff249316f2cb167a3255f9e'
V1064_KEYS = tuple(k for k in V1062_KEYS if k!='signal_key')
V1064_STARTUP = frozenset((247,251,290,294))
V1064_TRANSITION = frozenset((1335288,1335292,1335296,1335297,1335323))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def v1062_scope(data):
    selected = sorted(({k:r[k] for k in V1062_KEYS} for r in data),
                      key=lambda r:(r['device'],r['at'],r['field_id']))
    require(len(selected)==350 and len({r['frame_id'] for r in selected})==36
            and sum(r['signal_id'] is not None for r in selected)==332
            and sha256(canonical(selected).encode()).hexdigest()==V1062_SCOPE_SHA256,
            'V1062_SCOPE_MISMATCH')


def v1064_scope(data):
    selected=sorted(({k:r[k] for k in V1064_KEYS} for r in data),
                    key=lambda r:(r['device'],r['at'],r['field_id']))
    require(len(selected)==81 and {r['frame_id'] for r in selected}==V1064_STARTUP|V1064_TRANSITION
            and sum(r['signal_id'] is not None for r in selected)==77
            and sum(r['frame_id'] in V1064_STARTUP for r in selected)==14
            and sha256(canonical(selected).encode()).hexdigest()==V1064_SCOPE_SHA256,
            'V1064_SCOPE_MISMATCH')


def packet_policy(data):
    policies={r['proof']['policy'] for r in data}
    require(len(policies)==1 and policies <= {retro.POLICY,retro.V1062_POLICY,V1064_POLICY},
            'UNSUPPORTED_POLICY')
    policy=next(iter(policies))
    if policy==retro.V1062_POLICY:
        v1062_scope(data)
    elif policy==V1064_POLICY:
        v1064_scope(data)
    return policy


def number(value):
    return None if value is None else Decimal(value)


def packet(raw, digest):
    require(0 < len(raw) <= LIMIT and sha256(raw).hexdigest() == digest, 'SOURCE_HASH')
    lines = raw.decode('utf-8-sig').splitlines()
    require(1 <= len(lines) <= 1000, 'ROW_LIMIT')
    data = [json.loads(line) for line in lines]
    fields, signals, frames = set(), set(), set()
    for r in data:
        require(r['policy'] == 'bracket_good_vacant' and r['proof']['policy'] in (retro.POLICY,retro.V1062_POLICY,V1064_POLICY),
                'UNSUPPORTED_POLICY')
        device, stamp = r['device'], datetime.fromisoformat(r['at'])
        require(device in (1, 2) and stamp.tzinfo is None, 'DEVICE_OR_TIME')
        key = (device, stamp, r['field_id'])
        require(key not in fields, 'DUPLICATE_FIELD')
        fields.add(key)
        frames.add(r['frame_id'])
        if r['signal_id'] is not None:
            key = (device, stamp, r['signal_id'])
            require(key not in signals, 'DUPLICATE_SIGNAL')
            signals.add(key)
    require(len(frames) <= 64, 'FRAME_LIMIT')
    packet_policy(data)
    return data, lines


def affected_days(data):
    """Conservative Kyiv days for power/counter brackets (up to 300 s).

    Called only after successful independent verification. All stages may
    rebuild the same day; future days are never scheduled.
    """
    today = datetime.now(ZONE).date()
    days = set()
    for r in data:
        stamp = datetime.fromisoformat(r['at']).replace(tzinfo=ZoneInfo('UTC'))
        first = (stamp - timedelta(seconds=300)).astimezone(ZONE).date()
        last = (stamp + timedelta(seconds=300)).astimezone(ZONE).date()
        require(stamp.astimezone(ZONE).date() <= today, 'FUTURE_LOCAL_DAY')
        while first <= min(last, today):
            days.add(first.isoformat())
            first += timedelta(days=1)
    return sorted(days)


def check_batch(cur, digest, data, lines):
    cur.execute('SELECT row_count FROM rakurs_import_batches WHERE sha256=%s', (digest,))
    require(cur.fetchone() == (len(data),), 'BATCH_INCOMPLETE')
    cur.execute('SELECT source_row,device_id,observed_at_utc,metric,value_text,original_json,'
                'fingerprint,source_kind,sample_key FROM rakurs_import_values '
                'WHERE batch_sha256=%s ORDER BY source_row LIMIT 1001', (digest,))
    rows = cur.fetchall()
    require(len(rows) == len(data), 'BATCH_COUNT')
    for i, (r, row, line) in enumerate(zip(data, rows, lines), 1):
        at = datetime.fromisoformat(r['at'])
        name = 'field:' + str(r['field_id'])
        key = sha256(json.dumps(['archive', r['device'], at.isoformat(), name]).encode()).hexdigest()
        value = r['text_value'] if r['value'] is None else r['value']
        require(row[:5] == (i, r['device'], at, name, value) and
                canonical(parse_json(row[5])) == canonical(r) and
                row[6:] == (sha256(line.encode()).hexdigest(), 'archive', key),
                'IMPORT_MISMATCH_LINE_' + str(i))


def indexed(cur, query, keys, width):
    out = {}
    for i in range(0, len(keys), 200):
        part = keys[i:i+200]
        marks = ','.join(['(' + replay.marks(range(width)) + ')'] * len(part))
        cur.execute(query + ' IN (' + marks + ')', tuple(v for k in part for v in k))
        for row in cur.fetchall():
            key = tuple(row[:width])
            require(key in part and key not in out, 'AMBIGUOUS_KEY')
            out[key] = row[width:]
    return out


def occupancy(cur, data):
    fields = [(r['device'], r['field_id'], datetime.fromisoformat(r['at'])) for r in data]
    signals = [(r['device'], r['signal_id'], k[2]) for k, r in zip(fields, data)
               if r['signal_id'] is not None]
    fk = 'device_id,field_id,observed_at_utc'
    sk = 'device_id,signal_id,observed_at_utc'
    measurements = indexed(cur, f'SELECT {fk},value_decimal,value_text,raw_registers_json,quality,'
                           f'ingest_source FROM rakurs_modbus_field_samples WHERE ({fk})', fields, 3)
    evidence = indexed(cur, f'SELECT {fk},frame_id,poll_id,signal_id,mapping_revision '
                       f'FROM rakurs_decoded_evidence WHERE ({fk})', fields, 3)
    samples = indexed(cur, f'SELECT {sk},value_decimal,quality,ingest_source '
                      f'FROM rakurs_samples WHERE ({sk})', signals, 3)
    proofs = indexed(cur, 'SELECT frame_id,field_id,device_id,poll_id,observed_at_utc,mapping_revision,'
                     'policy,proof_json FROM rakurs_historical_replay_evidence WHERE (frame_id,field_id)',
                     [(r['frame_id'], r['field_id']) for r in data], 2)
    states = []
    for k, r in zip(fields, data):
        f, e = measurements.get(k), evidence.get(k)
        s = samples.get((k[0], r['signal_id'], k[2]))
        proof = proofs.get((r['frame_id'], k[1]))
        if not any((f, e, s, proof)):
            states.append('vacant')
            continue
        matches = (f is not None and f[:2] == (number(r['value']), r['text_value'])
                   and parse_json(f[2]) == r['raw_words'] and f[3:] == ('good', SOURCE)
                   and e == (r['frame_id'], r['poll_id'], r['signal_id'], r['mapping_revision'])
                   and (r['signal_id'] is None or s == (number(r['signal_value']), 'good', SOURCE)))
        if r['proof']['policy'] in (retro.V1062_POLICY,V1064_POLICY) and proof is None:
            matches=False
        if proof:
            actual = parse_json(proof[5])
            if isinstance(actual, dict):
                actual.pop('import_batch_sha256', None)
            matches = matches and proof[:5] == (k[0], r['poll_id'], k[2], r['mapping_revision'],
                                                r['proof']['policy']) and actual == r['proof']
        states.append('present' if matches else 'conflict')
    return states


def export(digest):
    from standalone import file_import, jsonl_intake
    from standalone.mysql_transport import VerifiedTLSConnection, mysql_tls_options
    raw = jsonl_intake._read_received(jsonl_intake._inbox(), digest, 'source.jsonl', LIMIT)
    data, lines = packet(raw, digest)
    with closing(file_import.connect()) as db, db.cursor() as cur:
        cur.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        check_batch(cur, digest, data, lines)
        db.rollback()
    path = Path('/etc/rakurs/mysql_password')
    meta = path.lstat()
    require(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.geteuid()
            and not meta.st_mode & 0o077, 'WEB_CREDENTIAL_PERMISSIONS')
    with closing(VerifiedTLSConnection(host='192.168.5.30', database='rakurs', user='rakurs_web',
                 password=path.read_text().rstrip('\r\n'), autocommit=False, connect_timeout=4,
                 read_timeout=12, **mysql_tls_options(require_verified=True))) as db, db.cursor() as cur:
        cur.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        cur.execute("SELECT TABLE_NAME,ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                    "AND TABLE_NAME IN ('rakurs_modbus_field_samples','rakurs_samples',"
                    "'rakurs_decoded_evidence','rakurs_historical_replay_evidence')")
        engines = cur.fetchall()
        require(len(engines) == 4 and all(row[1] == 'InnoDB' for row in engines), 'ENGINE')
        states = occupancy(cur, data)
        db.rollback()
    require(not sys.stdout.isatty(), 'PIPE_REQUIRED')
    sys.stdout.buffer.write(canonical(states).encode() + b'\n' + raw)


def verified_value(r, binding, frame, identity):
    result = decode_binding(binding, frame, identity)
    require(result and result['state'] == 'good', 'REJECTED_VALUE')
    signal = binding['signal_id']
    value = (dashboard_value(result['value_decimal'], binding['field_unit'], binding['signal_unit'])
             if signal is not None else None)
    require((binding['field_id'], signal, binding['signal_key'], result['mapping_revision'],
             result['words'], result['value_decimal'], result['value_text'], value) ==
            (r['field_id'], r['signal_id'], r['signal_key'], r['mapping_revision'],
             r['raw_words'], number(r['value']), r['text_value'], number(r['signal_value'])),
            'DECODE_MISMATCH')
    return result


def expected_identity(binding, revision):
    variants = [(parse_json(binding['identity_words_json']), binding['mapping_revision']),
                *approved_identity_variants(binding)]
    matches = [words for words, rev in variants if rev == revision]
    require(len(matches) == 1, 'UNAPPROVED_REVISION')
    return {int(k): v for k, v in matches[0].items()}


def independent_brackets(timeline, frame, expected, *, policy=retro.POLICY):
    # Timeline.strict must still check words from the target itself. For
    # retrospective proof neither side may use the target timestamp.
    stamp = frame['captured_at_utc']
    horizon=bulk.HORIZON if policy==retro.POLICY else timedelta(seconds=retro.V1062_LIMIT_SECONDS)
    proof = []
    fid = frame['frame_id']
    for addr, value in sorted(expected.items()):
        times = timeline.times[addr]
        item = {'address': addr}
        left, right = bisect_left(times, stamp), bisect_right(times, stamp)
        for row in timeline.rows[addr][left:right]:
            require(timeline.source(frame, addr, row) == value,
                    f'IDENTITY_CONFLICT frame={fid} address={addr}')
        for side, index in [('before', left - 1), ('after', right)]:
            where = f'frame={fid} address={addr} side={side}'
            require(0 <= index < len(times) and abs(times[index] - stamp) <= horizon,
                    'MISSING_NEIGHBOR ' + where)
            row = timeline.rows[addr][index]
            require(timeline.source(frame, addr, row) == value, 'NEIGHBOR_CONFLICT ' + where)
            item[side] = {'frame_id': row['frame_id'], 'matches': True}
        proof.append(item)
    return retro.accepted_identity(frame, expected, proof, timeline.sources, policy=policy)


def firmware_proof(cur,timeline,frame,expected):
    """A bounded value-equivalence proof, never an inferred captured identity."""
    fid=frame['frame_id']; stamp=frame['captured_at_utc']; startup=fid in V1064_STARTUP
    require(startup or fid in V1064_TRANSITION,'V1064_FRAME_SCOPE')
    require(frame['device_id'] in (1,2) and frame['slave_id']==frame['device_id']
            and frame['transport'] in ('gateway','modbus-tcp')
            and set(expected)==retro.IDENTITY_ADDRESSES,'V1064_TARGET_IDENTITY')
    before={}; after={}; sources={}; oldest=latest=stamp
    def source(a,row):
        word=timeline.source(frame,a,row)
        src=timeline.sources[row['frame_id']]
        require(all(src[k]==frame[k] for k in ('device_id','slave_id','serial_number','transport')),
                'V1064_SOURCE_IDENTITY')
        return word,src
    for a in sorted(expected):
        times=timeline.times[a]; left=bisect_left(times,stamp);right=bisect_right(times,stamp)
        detail={};sources[str(a)]=detail
        if startup:
            # Not just absent from the local timeline: no earlier good physical
            # identity observation in the retained archive for this address.
            cur.execute("SELECT frame_id FROM rakurs_modbus_register_samples "
                "WHERE device_id=%s AND function_code=3 AND register_address=%s "
                "AND observed_at_utc<=%s AND quality='good' AND ingest_source IN "+worker.SOURCE_SQL+
                " ORDER BY observed_at_utc DESC,poll_id DESC,frame_id DESC LIMIT 1",
                (frame['device_id'],a,stamp))
            require(cur.fetchone() is None,'V1064_STARTUP_PRIOR_IDENTITY')
        else:
            require(left>0,'V1064_NO_BEFORE')
            row=timeline.rows[a][left-1];word,src=source(a,row)
            require(src['captured_at_utc']<stamp and src['poll_id']<frame['poll_id'],'V1064_BEFORE_ORDER')
            before[a]=word;oldest=min(oldest,src['captured_at_utc'])
            detail['before']={'frame_id':src['frame_id'],'poll_id':src['poll_id']}
        require(right<len(times),'V1064_NO_AFTER')
        row=timeline.rows[a][right];word,src=source(a,row)
        require(src['captured_at_utc']>stamp and src['poll_id']>frame['poll_id'],'V1064_AFTER_ORDER')
        after[a]=word;latest=max(latest,src['captured_at_utc'])
        detail['after']={'frame_id':src['frame_id'],'poll_id':src['poll_id']}
    require(after==expected,'V1064_AFTER_PROFILE')
    span=(latest-oldest).total_seconds()
    if startup:
        require(0<span<=6,'V1064_STARTUP_AGE')
    else:
        require(0<span<=900 and {a for a in expected if before[a]!=after[a]}=={15}
                and (before[15],after[15])==(4485,4486),'V1064_TRANSITION_BOUNDS')
    observations=0
    # Check all observations in the entire bracket, not just nearest endpoints.
    for a in sorted(expected):
        changed=False
        for row in timeline.rows[a]:
            if not oldest<=row['observed_at_utc']<=latest:continue
            word,src=source(a,row);observations+=1
            if not startup and a==15:
                require(word in (4485,4486),'V1064_THIRD_PROFILE')
                if word==4486:changed=True
                require(not changed or word==4486,'V1064_PROFILE_REVERSION')
            else:
                require(word==after[a],'V1064_INTERVENING_CONFLICT')
    identity={str(k):v for k,v in after.items()}
    prior={str(k):v for k,v in before.items()}
    proof=dict(policy=V1064_POLICY,mode='startup_future_only' if startup else 'approved_r15_transition',
        captured_identity_status='not_established',mapping_revision_role='after_profile_decoding_reference_only',
        device_id=frame['device_id'],frame_id=fid,poll_id=frame['poll_id'],
        observed_at_utc=stamp.isoformat()+'Z',span_seconds=span,
        before_profile_sha256=sha256(canonical(prior).encode()).hexdigest() if prior else None,
        after_profile_sha256=sha256(canonical(identity).encode()).hexdigest(),
        sources=sources,intervening_observations=observations)
    return identity,prior,proof


def firmware_value(r,binding,frame,identity,prior):
    variants=[(parse_json(binding['identity_words_json']),binding['mapping_revision']),
              *approved_identity_variants(binding)]
    require(len(variants)>=2 and any(words==identity for words,_ in variants)
            and (not prior or any(words==prior for words,_ in variants)),'V1064_UNAPPROVED_ENDPOINT')
    reference=verified_value(r,binding,frame,identity)
    keys=('value_decimal','value_text','state','words')
    for words,rev in variants:
        result=decode_binding(binding,frame,words)
        require(result is not None and result['mapping_revision']==rev
                and all(result[k]==reference[k] for k in keys),'V1064_NON_EQUIVALENT_RULE')
    return reference


def prepare(cur, data, states, *, build_proof=False):
    require(len(data) == len(states) and set(states) <= {'vacant','present','conflict'}, 'STATES')
    policy=packet_policy(data)
    require(not build_proof or policy==V1064_POLICY,'PROOF_BUILD_POLICY')
    cur.execute('SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1')
    checkpoint = cur.fetchone()['last_poll_id']
    by_frame = defaultdict(list)
    for r, state in zip(data, states):
        by_frame[r['frame_id']].append((r, state))
    cur.execute(worker.FRAME_SQL + 'WHERE f.id IN (' + replay.marks(by_frame) + ')', tuple(by_frame))
    frames = {f['frame_id']: f for f in cur.fetchall()}
    require(frames.keys() == by_frame.keys(), 'MISSING_RAW_FRAME')
    bindings = {}
    for device in sorted({r['device'] for r in data}):
        cur.execute(BINDINGS + ' AND b.device_id=%s', (device,))
        for b in cur.fetchall():
            key = (device, b['field_id'])
            require(key not in bindings, 'DUPLICATE_BINDING')
            bindings[key] = b
    ordered = sorted((dict(f, at=f['captured_at_utc']) for f in frames.values()),
                     key=lambda f: (f['device_id'], f['at'], f['frame_id']))
    pending = []
    for group in bulk.groups(ordered):
        device = group[0]['device_id']
        timeline = bulk.Timeline(cur, device, group[0]['at'], group[-1]['at'], retro.IDENTITY_ADDRESSES,
                                 **({'horizon':timedelta(seconds=retro.V1062_LIMIT_SECONDS)} if policy in (retro.V1062_POLICY,V1064_POLICY) else {}))
        for raw in group:
            fid = raw['frame_id']
            require(raw['poll_id'] <= checkpoint, 'AHEAD_OF_DECODER')
            frame = worker.verified_frame(cur, raw)
            selected = []
            expected = None
            for r, state in by_frame[fid]:
                require((device, frame['poll_id'], frame['at']) ==
                        (r['device'], r['poll_id'], datetime.fromisoformat(r['at'])), 'FRAME_METADATA')
                binding = bindings.get((device, r['field_id']))
                require(binding, 'MISSING_BINDING')
                words = expected_identity(binding, r['mapping_revision'])
                require(expected is None or expected == words, 'MIXED_IDENTITY')
                expected = words
                selected.append((r, state, binding))
            if policy==V1064_POLICY:
                identity,prior,proof=firmware_proof(cur,timeline,frame,expected)
            else:
                strict = timeline.strict(frame, expected)
                require(all(expected[int(k)] == v for k, v in strict.items()), 'IDENTITY_CONFLICT')
                accepted = independent_brackets(timeline, frame, expected,
                                                **({'policy':policy} if policy==retro.V1062_POLICY else {}))
                require(accepted, f'BRACKETS_REJECTED frame={fid}')
                identity, proof = accepted
            decoded = []
            for r, state, binding in selected:
                if build_proof:
                    r['proof']=proof
                require(proof == r['proof'], f'BRACKET_PROOF_MISMATCH frame={fid}')
                value = (firmware_value(r,binding,frame,identity,prior) if policy==V1064_POLICY
                         else verified_value(r, binding, frame, identity))
                if state == 'vacant':
                    decoded.append((binding, value))
            if decoded:
                pending.append((frame, decoded, proof))
    return pending


def commit_packet(db, pending, digest):
    # Do not block live checkpoint updates during the timeline reads.
    with db.cursor() as cur:
        cur.execute('SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1 FOR UPDATE')
        checkpoint = cur.fetchone()['last_poll_id']
        wanted = defaultdict(dict)
        for frame, pairs, proof in pending:
            require(frame['poll_id'] <= checkpoint, 'CHECKPOINT_MOVED')
            for b, _ in pairs:
                wanted[b['device_id']][b['field_id']] = b
        for device, bindings in sorted(wanted.items()):
            cur.execute(BINDINGS + ' AND b.device_id=%s AND b.field_id IN (' +
                        replay.marks(bindings) + ') FOR SHARE', (device, *bindings))
            fresh = cur.fetchall()
            require(len(fresh) == len(bindings) and {b['field_id']: b for b in fresh} == bindings,
                    'BINDINGS_CHANGED')
        for frame, pairs, proof in pending:
            require(write_decoded_frame(db, frame, pairs) == len(pairs), 'INSERT_CONFLICT')
            encoded = canonical(dict(proof, import_batch_sha256=digest))
            cur.executemany('INSERT INTO rakurs_historical_replay_evidence '
                            '(frame_id,field_id,device_id,poll_id,observed_at_utc,mapping_revision,'
                            'policy,proof_json,replayed_at_utc) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6))',
                            [(frame['frame_id'], b['field_id'], frame['device_id'], frame['poll_id'],
                              frame['at'], v['mapping_revision'], proof['policy'], encoded) for b, v in pairs])
            require(cur.rowcount == len(pairs), 'INCOMPLETE_PROVENANCE')
    db.commit()


def missing_grants(cur):
    cur.execute('SHOW GRANTS')
    scopes = set()
    for row in cur.fetchall():
        grant = next(iter(row.values())).replace(chr(96), '')
        privileges, sep, target = grant.partition(' ON ')
        if sep and 'INSERT' in privileges.removeprefix('GRANT ').split(', '):
            scopes.add(target.split(' TO ')[0])
    tables = {'rakurs_modbus_field_samples', 'rakurs_samples', 'rakurs_decoded_evidence',
              'rakurs_historical_replay_evidence'}
    return sorted(t for t in tables if 'rakurs.' + t not in scopes)


def run(db, digest, data, states, approval=None):
    plan = sha256(canonical([digest, states]).encode()).hexdigest()
    try:
        with db.cursor() as cur:
            cur.execute('SET SESSION MAX_EXECUTION_TIME=5000')
            cur.execute('SET SESSION innodb_lock_wait_timeout=4')
            cur.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT' +
                        (', READ ONLY' if approval is None else ''))
            missing = missing_grants(cur)
            print('DECODER_DIRECT_INSERT=' + (','.join(missing) + ' MISSING' if missing else 'PASS'))
            pending = prepare(cur, data, states)
        require('conflict' not in states, 'OCCUPIED_OR_INCOMPLETE_KEYS')
        count = sum(len(pairs) for _, pairs, _ in pending)
        require(count == states.count('vacant'), 'INCOMPLETE_PLAN')
        signals = sum(b['signal_id'] is not None for _, pairs, _ in pending for b, _ in pairs)
        print('VERIFIED_FIELDS=%d PENDING_FIELDS=%d PENDING_SIGNALS=%d' % (len(data), count, signals))
        if approval is None or not pending:
            db.rollback()
            print('ARCHIVE_WRITES=0')
            print('PLAN_SHA256=' + plan if pending else 'ARCHIVE_COMPLETE=PASS')
            return
        require(approval == plan, 'PLAN_CHANGED')
        require(not missing, 'MISSING_DIRECT_INSERT')
        commit_packet(db, pending, digest)
        print('ARCHIVE_COMMIT=PASS FIELDS=%d SIGNALS=%d' % (count, signals))
    except BaseException:
        db.rollback()
        raise


def main():
    p = argparse.ArgumentParser()
    p.add_argument('mode', choices=['export','audit','apply','verify'])
    p.add_argument('sha256')
    p.add_argument('approval', nargs='?')
    args = p.parse_args()
    require(re.fullmatch(r'[0-9a-f]{64}', args.sha256), 'INVALID_DIGEST')
    require((args.mode == 'apply') == (args.approval is not None), 'MODE')
    if args.approval is not None:
        require(re.fullmatch(r'[0-9a-f]{64}', args.approval), 'INVALID_APPROVAL')
    if args.mode == 'export':
        export(args.sha256)
        return
    header = sys.stdin.buffer.readline(65536)
    require(header, 'SOURCE_UNAVAILABLE')
    states = json.loads(header)
    data, _ = packet(sys.stdin.buffer.read(LIMIT+1), args.sha256)
    print('BATCH_ROWS=%d FRAMES=%d SIGNALS=%d' % (len(data), len({r['frame_id'] for r in data}),
                                               sum(r['signal_id'] is not None for r in data)))
    print('ARCHIVE_KEYS=' + canonical(Counter(states)))
    print('LOCAL_DAYS=' + canonical(Counter(datetime.fromisoformat(r['at']).replace(
        tzinfo=ZoneInfo('UTC')).astimezone(ZONE).date().isoformat() for r in data)))
    if args.mode == 'verify':
        require(set(states) == {'present'} and len(states) == len(data), 'READBACK_INCOMPLETE')
    if 'conflict' in states:
        print('CONFLICT_KEYS=' + canonical([[r['device'], r['frame_id'], r['field_id']]
              for r, state in zip(data, states) if state == 'conflict'][:20]))
    with closing(worker.connect()) as db:
        run(db, args.sha256, data, states, args.approval)
    if args.mode == 'verify':
        print('AFFECTED_DAYS=' + canonical(affected_days(data)))


if __name__ == '__main__':
    import pymysql
    try:
        main()
    except pymysql.MySQLError as error:
        print('MYSQL_ERROR=' + str(error.args[0]), file=sys.stderr)
        if error.args[0] in (1142, 1143, 1146, 1054):
            print(str(error.args[1])[:240], file=sys.stderr)
        raise SystemExit(1)
