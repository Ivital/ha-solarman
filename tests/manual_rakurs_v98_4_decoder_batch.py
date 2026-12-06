"""No live DB or hardware. SQL fixture with production PKs and equivalent
parameter/UTC expression syntax. MySQL execution is verified by the actual
decoder after controlled deployment, not claimed from SQLite.
"""
from datetime import datetime
from decimal import Decimal
import sqlite3
from standalone.verified_decode import write_decoded, write_decoded_frame, DecodeError

STAMP=datetime(2026,12,6,23,40,12,108623)
FRAME={"device_id":2,"captured_at_utc":STAMP,"poll_id":123,"frame_id":456}
REV="a"*64
TABLES=("rakurs_modbus_field_samples","rakurs_samples","rakurs_decoded_evidence")

class Cursor:
    def __init__(self,db):self.db=db;self.cur=db.conn.cursor()
    def __enter__(self):return self
    def __exit__(self,*args):self.cur.close()
    def execute(self,sql,args=()):
        self.db.calls+=1
        sql=sql.replace("%s","?").replace("UTC_TIMESTAMP(6)","'2026-12-06 23:40:20.000000'")
        self.cur.execute(sql,tuple(str(x) if isinstance(x,(Decimal,datetime)) else x for x in args))
    @property
    def rowcount(self):return self.cur.rowcount
    def fetchone(self):
        r=self.cur.fetchone()
        return dict(r) if r is not None else None
    def fetchall(self):return [dict(r) for r in self.cur.fetchall()]

class DB:
    def __init__(self):
        self.conn=sqlite3.connect(":memory:")
        self.conn.row_factory=sqlite3.Row
        self.calls=0
        self.conn.executescript("""
          CREATE TABLE rakurs_modbus_field_samples(device_id INT,field_id INT,observed_at_utc TEXT,
            received_at_utc TEXT,value_decimal TEXT,value_text TEXT,raw_registers_json TEXT,quality TEXT,ingest_source TEXT,
            PRIMARY KEY(device_id,field_id,observed_at_utc));
          CREATE TABLE rakurs_samples(device_id INT,signal_id INT,observed_at_utc TEXT,
            received_at_utc TEXT,value_decimal TEXT,quality TEXT,ingest_source TEXT,
            PRIMARY KEY(device_id,signal_id,observed_at_utc));
          CREATE TABLE rakurs_decoded_evidence(device_id INT,field_id INT,observed_at_utc TEXT,
            poll_id INT,frame_id INT,signal_id INT,mapping_revision TEXT,
            PRIMARY KEY(device_id,field_id,observed_at_utc));
        """)
    def cursor(self):return Cursor(self)
    def rows(self):
        return {t:[tuple(x) for x in self.conn.execute("SELECT * FROM "+t+" ORDER BY 1,2,3")] for t in TABLES}

def fixture(n):
    out=[]
    for i in range(1,n+1):
        b={"device_id":2,"field_id":i,"signal_id":None if i%3==0 else i,
           "field_unit":"W","signal_unit":"kW"}
        r={"state":"good","value_decimal":None if i%3==0 else Decimal(i-20),
           "value_text":"enum" if i%3==0 else None,"words":[(i-20)%65536],"mapping_revision":REV}
        out.append((b,r))
    out.append(({"device_id":2,"field_id":n+1}, {"state":"sentinel"}))
    return out

def old(db,records,frame=FRAME):
    return sum(write_decoded(db,b,frame,r) for b,r in records)

def new(db,records,frame=FRAME):
    return write_decoded_frame(db,frame,records)

def expect_error(fn,kind):
    try:fn()
    except kind:return
    raise AssertionError("Expected "+kind.__name__)

def main():
    for n in (1,63,257):
        a,b=DB(),DB()
        records=fixture(n)
        assert old(a,records)==new(b,records)==n
        a.conn.commit();b.conn.commit()
        assert a.rows()==b.rows()
        old_calls,new_calls=a.calls,b.calls
        assert old(a,records)==new(b,records)==0
        assert a.rows()==b.rows()
        print("FRAME_PARITY",n,"old_sql",old_calls,"new_sql",new_calls,flush=True)
        if n==63:assert new_calls==4 and old_calls>200
        # Same key, different revision must never overwrite previous evidence.
        conflict=[(records[0][0],dict(records[0][1],mapping_revision="b"*64))]
        for db,writer in ((a,old),(b,new)):
            before=db.rows()
            expect_error(lambda:writer(db,conflict),DecodeError)
            db.conn.rollback()
            assert before==db.rows()
        # Partially replayed frame: skip only exact existing records.
        a,b=DB(),DB()
        assert old(a,records[:1])==new(b,records[:1])==1
        a.conn.commit();b.conn.commit()
        assert old(a,records)==new(b,records)==n-1
        assert a.rows()==b.rows()
        a.conn.close();b.conn.close()
    # Duplicate signal keys would violate the archive PK; no upsert or partial commit.
    records=fixture(2)
    records[1]=(dict(records[1][0],signal_id=1),records[1][1])
    for writer in (old,new):
        db=DB()
        expect_error(lambda:writer(db,records),sqlite3.IntegrityError)
        db.conn.rollback()
        assert all(not v for v in db.rows().values())
    db=DB()
    r=fixture(1)[0]
    expect_error(lambda:new(db,[r,r]),DecodeError)
    expect_error(lambda:new(db,[(dict(r[0],device_id=1),r[1])]),DecodeError)
    expect_error(lambda:new(db,[(r[0],dict(r[1],value_decimal=Decimal("0.0000001")))]),DecodeError)
    expect_error(lambda:new(db,fixture(624)),DecodeError)
    assert new(db,[(r[0],None),(r[0],{"state":"sentinel"})])==0
    assert db.calls==0 and all(not v for v in db.rows().values())
    print("DECODER_FRAME_BATCH_FIXTURE=PASS",flush=True)

if __name__=="__main__":main()
