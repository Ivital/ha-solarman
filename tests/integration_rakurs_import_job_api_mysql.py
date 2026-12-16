"""Stored procedures and append-only events on disposable MySQL. Never production."""
import os
import secrets
import pymysql

PORT=int(os.environ["RAKURS_TEST_MYSQL_PORT"])
ROOT_PASSWORD=os.environ["RAKURS_TEST_MYSQL_PASSWORD"]
BATCH="d"*64
OTHER="e"*64
PLAN="f"*64


def connect(user,password):
    return pymysql.connect(host="127.0.0.1",port=PORT,user=user,password=password,
                           database="rakurs",autocommit=True,connect_timeout=5,
                           read_timeout=10,write_timeout=10)


def call(db,name,args):
    with db.cursor() as cur:
        cur.callproc(name,args)
        results=[]
        while True:
            if cur.description:
                results.append(cur.fetchall())
            if not cur.nextset():
                return results


def mutate(db,actor,batch,action,plan=None):
    return call(db,"rakurs_import_job_mutate",(actor,batch,action,plan))


def read(db,actor,batch,after=0):
    return call(db,"rakurs_import_job_read",(actor,batch,after))


def rejected(fn,code):
    try:
        fn()
    except pymysql.MySQLError as exc:
        assert exc.args[0]==code,exc
    else:
        raise AssertionError("Expected rejection")


def main():
    password=secrets.token_hex(24)
    with connect("root",ROOT_PASSWORD) as root:
        with root.cursor() as cur:
            cur.execute("CREATE USER 'queue_api_fixture'@'%%' IDENTIFIED BY %s",(password,))
            for proc in ("rakurs_import_job_mutate","rakurs_import_job_read"):
                cur.execute("GRANT EXECUTE ON PROCEDURE rakurs."+proc+" TO 'queue_api_fixture'@'%'")
            for batch,owner in ((BATCH,7),(OTHER,8)):
                cur.execute("INSERT INTO rakurs_import_batches (sha256,filename,options_json,user_id,row_count,created_utc) "
                            "VALUES (%s,'test.jsonl','[]',%s,1,UTC_TIMESTAMP(6))",(batch,owner))
            cur.execute("INSERT INTO rakurs_import_values (sample_key,batch_sha256,fingerprint,source_kind,device_id,observed_at_utc,metric,value_text,value_decimal,original_json,source_row) "
                        "VALUES (%s,%s,%s,'archive',1,'2025-01-01 12:00:00','field:7','1',1,%s,1)",
                        ("1"*64,BATCH,"2"*64,'{"policy":"bracket_good_vacant","proof":{},"frame_id":1}'))
        with connect("queue_api_fixture",password) as api:
            rejected(lambda:mutate(api,8,BATCH,"enqueue"),1644)
            rejected(lambda:mutate(api,8,OTHER,"enqueue"),1644)
            assert mutate(api,7,BATCH,"enqueue")[0][0][1:]==("audit","queued")
            mutate(api,7,BATCH,"enqueue")
            jobs,steps,events=read(api,7,BATCH)
            assert len(jobs)==1 and not steps and len(events)==1
            assert not any(read(api,8,BATCH))
            rejected(lambda:mutate(api,7,BATCH,"approve",PLAN),1644)
            with api.cursor() as cur:
                rejected(lambda:cur.execute("SELECT * FROM rakurs_import_jobs"),1142)
                rejected(lambda:cur.execute("UPDATE rakurs_import_jobs SET phase='apply'"),1142)
                rejected(lambda:cur.execute("DELETE FROM rakurs_import_job_events"),1142)
            with root.cursor() as cur:
                cur.execute("UPDATE rakurs_import_jobs SET phase='approval',state='waiting',plan_sha256=%s WHERE batch_sha256=%s",(PLAN,BATCH))
            rejected(lambda:mutate(api,7,BATCH,"approve","0"*64),1644)
            assert mutate(api,7,BATCH,"approve",PLAN)[0][0][1:]==("apply","queued")
            rejected(lambda:mutate(api,7,BATCH,"retry"),1644)
            jobs,steps,events=read(api,7,BATCH)
            assert len(events)==3 and jobs[0][3] is None
            assert len(read(api,7,BATCH,events[0][0])[2])==2
            # Trigger and queue transition roll back together.
            root.begin()
            with root.cursor() as cur:
                cur.execute("UPDATE rakurs_import_jobs SET phase='verify',state='queued' WHERE batch_sha256=%s",(BATCH,))
            root.rollback()
            assert len(read(api,7,BATCH)[2])==3
            assert read(api,7,BATCH)[0][0][1:3]==("apply","queued")
    print("IMPORT_API_EXECUTE_ONLY=PASS")
    print("IMPORT_API_OWNER_AND_APPROVAL=PASS")
    print("IMPORT_API_TRANSACTIONAL_EVENTS=PASS")


if __name__=="__main__":
    main()
