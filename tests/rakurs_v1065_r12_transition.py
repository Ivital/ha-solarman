"""Read-only V1065: exact R12 transition and physical telemetry continuity."""
from collections import Counter
from contextlib import closing
from datetime import datetime,timedelta
from decimal import Decimal
import json
from standalone import app, decoder_worker as w, historical_bulk as bulk, historical_replay as replay
from standalone.verified_decode import (parse_json,approved_identity_variants,decode_binding,dashboard_value)

TARGET=(1271477,1271506,1271534,1271538)
FIELDS=(153,154,155,156,160,161,180,185,186,187,188,189,190,191,192,193,194)
ADDRESSES=(3,4,5,6,7,11,12,14,15,17,18,19,20)
ANOMALY=datetime(2026,12,14,21,46,21,484954)
RECOVERY=datetime(2026,12,14,21,47,4,303686)
LO=ANOMALY-timedelta(minutes=3)
HI=RECOVERY+timedelta(minutes=3)

def emit(tag,**v):
    print(tag,json.dumps(v,sort_keys=True,default=str,ensure_ascii=False),flush=True)
def require(ok,reason):
    if not ok:raise ValueError(reason)
def variants(b):
    return [(parse_json(b['identity_words_json']),b['mapping_revision']),*approved_identity_variants(b)]
def load(cur,fid):
    cur.execute(w.FRAME_SQL+'WHERE f.id=%s',(fid,))
    raw=cur.fetchone()
    require(raw is not None,'Missing raw frame')
    return w.verified_frame(cur,raw)
def check_source(f,device):
    require(f['device_id']==device and f['slave_id']==device and f['function_code']==3 and
            f['transport'] in ('gateway','modbus-tcp'),'Unexpected physical source')
def identity_context(cur,f):
    timeline=bulk.Timeline(cur,1,LO,HI,ADDRESSES)
    series={}
    for a in ADDRESSES:
        entries=[]
        for row in timeline.rows[a]:
            if not LO<=row['observed_at_utc']<=HI:continue
            v=timeline.source(f,a,row)
            entries.append((row,v))
        series[a]=entries
        changes=[]
        for row,v in entries:
            if not changes or changes[-1][1]!=v:
                changes.append((row['observed_at_utc'],v,row['frame_id']))
        emit('V1065_IDENTITY_SERIES',address=a,observations=len(entries),
             transitions=changes if a not in range(3,8) else 'serial_redacted',
             distinct_values=len({v for _,v in entries}))
    r12=series[12]
    an=[(r,v) for r,v in r12 if v==256]
    require(len(an)==1 and an[0][0]['frame_id']==1271462 and
            an[0][0]['observed_at_utc']==ANOMALY,'R12 event mismatch')
    prev=[(r,v) for r,v in r12 if r['observed_at_utc']<ANOMALY]
    after=[(r,v) for r,v in r12 if r['observed_at_utc']>ANOMALY]
    require(prev and after and prev[-1][1]==after[0][1]==53770 and
            after[0][0]['frame_id']==1271542 and after[0][0]['observed_at_utc']==RECOVERY,
            'R12 adjacent normal observations mismatch')
    emit('V1065_R12',before=prev[-1][0],anomaly=an[0][0],after=after[0][0],
        span_s=(after[0][0]['observed_at_utc']-prev[-1][0]['observed_at_utc']).total_seconds(),
        anomalous_to_normal_s=(RECOVERY-ANOMALY).total_seconds(),
        other_identity_register_changes={a:len({v for _,v in rr}) for a,rr in series.items() if a!=12},
        compatibility_proven=False)
    return timeline

def sample(cur,table,key,device,ident,stamp):
    columns={
        'rakurs_decoded_evidence':'frame_id,mapping_revision',
        'rakurs_modbus_field_samples':'value_decimal,value_text,raw_registers_json,quality',
        'rakurs_samples':'value_decimal,quality',
    }
    cur.execute('SELECT '+columns[table]+' FROM '+table+' WHERE device_id=%s AND '+key+'=%s AND observed_at_utc=%s',
                (device,ident,stamp))
    return cur.fetchone()

def main():
    with closing(app.open_db()) as db,db.cursor() as cur:
        cur.execute('SET SESSION MAX_EXECUTION_TIME=5000')
        cur.execute('SET SESSION TRANSACTION READ ONLY')
        cur.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        cur.execute('SELECT CURRENT_USER() AS db_user')
        principal=cur.fetchone()['db_user']
        require(principal.split('@',1)[0]=='rakurs_web','Use existing read-side account')
        for table,cols in (
            ('rakurs_decoded_evidence','device_id,field_id,observed_at_utc,frame_id,mapping_revision'),
            ('rakurs_modbus_field_samples','device_id,field_id,observed_at_utc,value_decimal,value_text,raw_registers_json,quality'),
            ('rakurs_samples','device_id,signal_id,observed_at_utc,value_decimal,quality'),
        ):
            cur.execute('SELECT '+cols+' FROM '+table+' LIMIT 0')
        emit('V1065_READ_PERMISSIONS',principal='rakurs_web',tables=3,state='PASS')
        try:
            cur.execute('SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1')
            checkpoint=cur.fetchone()['last_poll_id']
            emit('V1065_SCOPE',lo_utc=LO,hi_utc=HI,checkpoint=checkpoint,
                 frames=TARGET,fields=FIELDS,mode='read_only')
            f=load(cur,TARGET[0]);check_source(f,1)
            timeline=identity_context(cur,f)
            bindings={}
            for d in (1,2):
                cur.execute(replay.BINDINGS_SQL.replace('SELECT b.*,','SELECT b.*,s.signal_key,')+
                    ' AND b.device_id=%s',(d,))
                rows=cur.fetchall()
                require(0<len(rows)<=624,'Unexpected binding inventory')
                if d==1:
                    selected=[b for b in rows if b['field_id'] in FIELDS]
                    actual={b['field_id'] for b in selected}
                    emit('V1065_BINDING_INVENTORY',device=d,selected=len(selected),
                         missing_ids=sorted(set(FIELDS)-actual),
                         bindings=[(b['field_id'],b['field_key'],b['signal_key']) for b in selected])
                    require(len(selected)==len(FIELDS) and actual==set(FIELDS),
                            'Target binding inventory mismatch')
                    keys={b['field_key'] for b in selected}
                    require(len(keys)==len(FIELDS),'Ambiguous target field key')
                else:
                    selected=[b for b in rows if b['field_key'] in keys]
                    found={b['field_key'] for b in selected}
                    emit('V1065_BINDING_INVENTORY',device=d,selected=len(selected),
                         missing_peer_keys=sorted(keys-found),
                         bindings=[(b['field_id'],b['field_key'],b['signal_key']) for b in selected])
                    require(len(selected)==len(found),'Ambiguous peer field key')
                    # Peer coverage is corroborating context, not target qualification.
                    require(bool(selected),'No corresponding peer bindings')
                bindings[d]=selected
            totals=Counter()
            for d in (1,2):
                cur.execute(w.FRAME_SQL+"WHERE f.device_id=%s AND f.captured_at_utc BETWEEN %s AND %s "
                    "AND f.start_address<=586 AND f.start_address+f.requested_count>694 "
                    "AND f.function_code=3 AND f.status='ok' AND p.quality='good' "
                    "AND p.ingest_source IN "+w.SOURCE_SQL+" ORDER BY f.captured_at_utc,f.id LIMIT 251",
                    (d,LO,HI))
                raw=cur.fetchall();require(0<len(raw)<=250,'Wide context bounded count')
                for rf in raw:
                    f=w.verified_frame(cur,rf);check_source(f,d)
                    require(f['poll_id']<=checkpoint,'Frame beyond checkpoint')
                    stamp=f['captured_at_utc'];fid=f['frame_id'];target=fid in TARGET
                    strict=w.identity_for(cur,f,ADDRESSES)
                    # Never pass unknown identity to a writer. For candidates,
                    # the reference is only the next independently observed profile.
                    if target:
                        require(d==1 and ANOMALY<stamp<RECOVERY and strict.get('12')==256,
                                'Target metadata or R12 mismatch')
                        reference={}
                        for a in ADDRESSES:
                            row=timeline.nearest(a,stamp,False,timedelta(seconds=300))
                            require(row and row['observed_at_utc']>stamp,'Missing future profile')
                            reference[str(a)]=timeline.source(f,a,row)
                        require(reference.get('12')==53770,'Wrong after profile')
                    else:
                        reference=strict
                    values={};candidate_fields=0;matched_context=0
                    for b in bindings[d]:
                        result=decode_binding(b,f,reference)
                        if not result or result['state']!='good':
                            require(not target,'Target reference decode failed')
                            continue
                        key=b['signal_key'] or b['field_key']
                        value=result['value_decimal']
                        if b['signal_id'] is not None:
                            value=dashboard_value(value,b['field_unit'],b['signal_unit'])
                        evidence=sample(cur,'rakurs_decoded_evidence','field_id',d,b['field_id'],stamp)
                        measure=sample(cur,'rakurs_modbus_field_samples','field_id',d,b['field_id'],stamp)
                        signal=None if b['signal_id'] is None else sample(cur,'rakurs_samples','signal_id',d,b['signal_id'],stamp)
                        values[key]=str(value) if value is not None else result['value_text']
                        if target:
                            require(not any((evidence,measure,signal)),'Candidate occupied')
                            require(decode_binding(b,f,strict) is None,'Unexpected strict admission')
                            for words,rev in variants(b):
                                other=decode_binding(b,f,words)
                                require(other and other['mapping_revision']==rev and
                                    all(other[k]==result[k] for k in ('state','words','value_decimal','value_text')),
                                    'Non-equivalent approved decode')
                            candidate_fields+=1
                            totals['candidate_fields']+=1
                            totals['candidate_signals']+=int(b['signal_id'] is not None)
                            emit('V1065_CANDIDATE',device=d,frame=fid,field=b['field_key'],field_id=b['field_id'],
                                signal=key,signal_id=b['signal_id'],raw_words=result['words'],value=result['value_decimal'],
                                signal_value=value if b['signal_id'] is not None else None,
                                reference_revision=result['mapping_revision'],at_utc=stamp,
                                captured_identity_status='unapproved',write_authorized=False)
                        else:
                            if (evidence and measure and evidence['frame_id']==fid and
                                evidence['mapping_revision']==result['mapping_revision'] and
                                measure['quality']=='good' and measure['value_decimal']==result['value_decimal'] and
                                measure['value_text']==result['value_text'] and parse_json(measure['raw_registers_json'])==result['words']
                                and (b['signal_id'] is None or signal and signal['quality']=='good' and signal['value_decimal']==value)):
                                matched_context+=1
                    totals['target_frames' if target else 'context_frames']+=1
                    totals['verified_context_fields']+=matched_context
                    emit('V1065_TELEMETRY',device=d,frame=fid,at_utc=stamp,
                        target=target,strict_r12=strict.get('12'),reference_r12=reference.get('12'),
                        candidate_fields=candidate_fields,matched_context_fields=matched_context,
                        values=values)
            require(totals['target_frames']==4 and totals['candidate_fields']==68 and totals['candidate_signals']==64,'Incomplete exact scope')
            emit('V1065_SUMMARY',counts=totals,compatibility_proven=False,
                 note='Reference decode and peer continuity are corroboration, not proof of unknown firmware compatibility.',
                 write_authorized=False)
        finally:
            db.rollback()
    print('MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nV1065_R12_AUDIT=COMPLETE',flush=True)
if __name__=='__main__':main()
