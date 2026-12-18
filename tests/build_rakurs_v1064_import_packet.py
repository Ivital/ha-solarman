"""V1064: build a read-only recovery packet for the existing web importer."""
from collections import Counter
from contextlib import closing
from pathlib import Path
import argparse
import sys
import rakurs_import_replay as imp

AUDIT_SHA256='b05abf4825b9082477671cd25ca4a5ce2c8c4f2513b7fae99d1d5fd9048a47bb'

def load(manifest,audit):
    lines=Path(manifest).read_text(encoding='utf-8').splitlines()
    rows=[imp.json.loads(x.split(' ',1)[1]) for x in lines if x.startswith('V1062_MANIFEST_ROW ')]
    imp.require('V1062_MANIFEST_AUDIT=COMPLETE' in lines and len(rows)==504 and
        imp.sha256(imp.canonical(rows).encode()).hexdigest()==imp.V1062_MANIFEST_SHA256,'MANIFEST_HASH')
    raw=Path(audit).read_bytes()
    imp.require(imp.sha256(raw).hexdigest()==AUDIT_SHA256,'AUDIT_HASH')
    lines=raw.decode('utf-8').splitlines()
    imp.require('V1063_INTEGRATED_AUDIT=COMPLETE' in lines,'AUDIT_INCOMPLETE')
    results=[imp.json.loads(x.split(' ',1)[1]) for x in lines if x.startswith('V1063_FIELD ')]
    imp.require(Counter(x['classification'] for x in results)=={
        'equivalent_values_revision_ambiguous':67,'startup_future_only_review':14,
        'unapproved_identity_quarantine':68},'AUDIT_SCOPE')
    lookup={(x['device'],x['frame'],x['field_id']):x for x in rows}
    out=[]
    for x in results:
        if x['classification']=='unapproved_identity_quarantine':continue
        r=lookup[x['device'],x['frame'],x['field_id']]
        imp.require(x['classification']==r['classification'] and x['existing'] is None and
            x['all_approved_values_equal'] and not x['write_authorized'],'AUDIT_FIELD')
        matches=[y for y in x['approved_profiles'] if not y['differs_after']]
        imp.require(len(matches)==1,'AFTER_PROFILE')
        y=matches[0];v=y['decoded']
        out.append(dict(device=x['device'],field_id=x['field_id'],signal_id=x['signal_id'],
            mapping_revision=y['revision'],at=r['at_utc'],poll_id=r['poll'],frame_id=x['frame'],
            raw_words=v['words'],value=v['field'],text_value=v['text'],signal_value=v['signal'],
            policy='bracket_good_vacant',proof={'policy':imp.V1064_POLICY}))
    imp.v1064_scope(out)
    return sorted(out,key=lambda r:(r['device'],r['at'],r['field_id']))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('manifest');p.add_argument('audit')
    args=p.parse_args()
    data=load(args.manifest,args.audit)
    with closing(imp.worker.connect()) as db, db.cursor() as cur:
        cur.execute('SET SESSION MAX_EXECUTION_TIME=5000')
        cur.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        try:
            cur.execute(imp.BINDINGS)
            bindings={(b['device_id'],b['field_id']):b for b in cur.fetchall()}
            for r in data:
                b=bindings[r['device'],r['field_id']]
                imp.require(b['signal_id']==r['signal_id'],'SIGNAL_BINDING')
                r['signal_key']=b['signal_key']
            pending=imp.prepare(cur,data,['vacant']*len(data),build_proof=True)
            imp.require(sum(len(pairs) for _,pairs,_ in pending)==81,'PACKET_INCOMPLETE')
        finally:
            db.rollback()
    raw=('\n'.join(imp.canonical(r) for r in data)+'\n').encode()
    digest=imp.sha256(raw).hexdigest()
    imp.packet(raw,digest)
    imp.require(not sys.stdout.isatty(),'OUTPUT_FILE_REQUIRED')
    sys.stdout.buffer.write(raw)
    print('V1064_PACKET=PASS FIELDS=81 SIGNALS=77 FRAMES=9 SHA256='+digest+
          ' MYSQL_WRITES=0 MODBUS_COMMANDS_SENT=0',file=sys.stderr,flush=True)

if __name__=='__main__':main()
