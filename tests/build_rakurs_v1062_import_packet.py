"""Build the exact V1062 JSONL packet for the existing web import. Read only.

Run under the existing decoder identity with the original V1062 manifest.
Stdout is exclusively JSONL; no database mutation, no equipment access.
"""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import sys

import rakurs_import_replay as imp


def selected_rows(path):
    lines=Path(path).read_text(encoding='utf-8').splitlines()
    imp.require('V1062_MANIFEST_AUDIT=COMPLETE' in lines,'MANIFEST_INCOMPLETE')
    rows=[imp.json.loads(x.split(' ',1)[1]) for x in lines if x.startswith('V1062_MANIFEST_ROW ')]
    imp.require(len(rows)==504 and imp.sha256(imp.canonical(rows).encode()).hexdigest()==
                imp.V1062_MANIFEST_SHA256,'MANIFEST_HASH')
    selected=[r for r in rows if r['classification']=='proposed_same_profile']
    imp.require(len(selected)==350 and all(r['before']==r['after'] and not r['write_authorized']
                for r in selected),'MANIFEST_SCOPE')
    return selected


def build(cur,selected):
    by_frame=defaultdict(list)
    for row in selected:
        by_frame[row['frame']].append(row)
    cur.execute('SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1')
    checkpoint=cur.fetchone()['last_poll_id']
    cur.execute(imp.worker.FRAME_SQL+'WHERE f.id IN ('+imp.replay.marks(by_frame)+')',tuple(by_frame))
    frames=cur.fetchall()
    imp.require({f['frame_id'] for f in frames}==set(by_frame),'MISSING_RAW_FRAME')
    bindings={}
    for device in (1,2):
        cur.execute(imp.BINDINGS+' AND b.device_id=%s',(device,))
        for b in cur.fetchall():
            key=(device,b['field_id'])
            imp.require(key not in bindings,'DUPLICATE_BINDING')
            bindings[key]=b
    ordered=sorted((dict(f,at=f['captured_at_utc']) for f in frames),
                   key=lambda f:(f['device_id'],f['at'],f['frame_id']))
    output=[]
    for group in imp.bulk.groups(ordered):
        device=group[0]['device_id']
        timeline=imp.bulk.Timeline(cur,device,group[0]['at'],group[-1]['at'],
            imp.retro.IDENTITY_ADDRESSES,horizon=timedelta(seconds=imp.retro.V1062_LIMIT_SECONDS))
        for raw in group:
            frame=imp.worker.verified_frame(cur,raw)
            fid=frame['frame_id']
            imp.require(frame['poll_id']<=min(checkpoint,1619199),'CHECKPOINT')
            rows=by_frame[fid]
            pairs=[];expected=None
            for r in rows:
                imp.require((device,frame['poll_id'],frame['at'])==
                    (r['device'],r['poll'],datetime.fromisoformat(r['at_utc'])),'FRAME_METADATA')
                b=bindings[device,r['field_id']]
                imp.require(b['field_key']==r['field'] and b['signal_id']==r['signal_id'],'BINDING_KEY')
                words=imp.expected_identity(b,r['before']['revision'])
                imp.require(expected is None or words==expected,'MIXED_IDENTITY')
                expected=words
                pairs.append((r,b))
            strict=timeline.strict(frame,expected)
            imp.require(all(expected[int(k)]==v for k,v in strict.items()),'IDENTITY_CONFLICT')
            accepted=imp.independent_brackets(timeline,frame,expected,policy=imp.retro.V1062_POLICY)
            imp.require(accepted is not None,'BRACKETS_REJECTED frame='+str(fid))
            identity,proof=accepted
            before={str(x['address']):x['before']['frame_id'] for x in proof['sources']}
            after={str(x['address']):x['after']['frame_id'] for x in proof['sources']}
            for r,b in pairs:
                imp.require(before==r['before_source_frames'] and after==r['after_source_frames'],
                            'MANIFEST_SOURCE_CHANGED')
                x=r['before']
                record=dict(device=device,field_id=r['field_id'],signal_id=r['signal_id'],
                    signal_key=b['signal_key'],mapping_revision=x['revision'],at=r['at_utc'],
                    poll_id=r['poll'],frame_id=fid,raw_words=x['words'],value=x['field'],
                    text_value=x['text'],signal_value=x['signal'],policy='bracket_good_vacant',proof=proof)
                imp.verified_value(record,b,frame,identity)
                output.append(record)
    imp.v1062_scope(output)
    return sorted(output,key=lambda r:(r['device'],r['at'],r['field_id']))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('manifest')
    args=p.parse_args()
    selected=selected_rows(args.manifest)
    with closing(imp.worker.connect()) as db,db.cursor() as cur:
        cur.execute('SET SESSION MAX_EXECUTION_TIME=5000')
        cur.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        try:rows=build(cur,selected)
        finally:db.rollback()
    raw=('\n'.join(imp.canonical(r) for r in rows)+'\n').encode()
    digest=imp.sha256(raw).hexdigest()
    imp.packet(raw,digest)
    imp.require(not sys.stdout.isatty(),'OUTPUT_FILE_REQUIRED')
    sys.stdout.buffer.write(raw)
    print('V1062_PACKET=PASS FIELDS=350 SIGNALS=332 FRAMES=36 SHA256='+digest+' MYSQL_WRITES=0',
          file=sys.stderr,flush=True)


if __name__=='__main__':main()
