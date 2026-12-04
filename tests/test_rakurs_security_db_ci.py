#!/usr/bin/env python3
"""Exercise real DB grants, transaction races, cookie revocation and request limits.
CI-only localhost:3308, fixed disposable schema/account.
"""
import io
import json
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import pymysql
from werkzeug.security import generate_password_hash
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import app as m
from standalone.config_api import MODEL

PASSWORD="ci-only-test-password"
LOGIN_PASSWORD="fixture-administrator-not-production"
COOKIE="rakurs_session"
def connect():
    return pymysql.connect(host="127.0.0.1",port=3308,user="rakurs_ci_web",password=PASSWORD,
        database="rakurs_security",cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,connect_timeout=3,read_timeout=10,write_timeout=5)

def account():
    with connect() as db:
        with db.cursor() as cur:
            cur.execute("SELECT id,session_version FROM rakurs_users WHERE username='admin'")
            return cur.fetchone()
def client():
    c=m.app.test_client()
    a=account()
    with c.session_transaction() as s:
        s.update(uid=a["id"],ver=a["session_version"],at=int(time.time()),csrf="fixture")
    return c
def login(c,ip,password):
    with c.session_transaction() as s:s["csrf"]="fixture"
    return c.post("/login",data={"csrf":"fixture","username":"admin","password":password},
        headers={"X-Real-IP":ip})
def payload(key,slot,slave):
    return dict(device_key=key,slot_no=slot,display_name=key,model=MODEL,transport="rtu_tcp",
        # Public IPv4 is a storage-only fixture: this suite never opens a
        # gateway socket or enables collection.
        gateway_ip="8.8.8.8",gateway_port=502,slave_id=slave,enabled=False)
def post(c,path,data):
    return c.post(path,json=data,headers={"X-CSRF-Token":"fixture"})
def race(jobs):
    barrier=threading.Barrier(len(jobs))
    def worker(job):
        c=client()
        barrier.wait(timeout=5)
        r=post(c,*job)
        return r.status_code,r.get_json()
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        return list(pool.map(worker,jobs))
def main():
    m.app.config.update(TESTING=True,SECRET_KEY="isolated-security-test-secret",AUTH_READY=True,
        SESSION_COOKIE_SECURE=False)
    with connect() as db:
        with db.cursor() as cur:
            cur.execute("SELECT DATABASE() AS db,VERSION() AS version")
            info=cur.fetchone();assert info["db"]=="rakurs_security"
            for table,column in [("rakurs_parallel_groups","group_key"),("rakurs_parallel_members","member_verified"),("rakurs_samples","value_decimal"),("rakurs_users","role")]:
                try:
                    cur.execute(f"UPDATE {table} SET {column}={column} WHERE 1=0")
                except pymysql.MySQLError as e:
                    assert e.args[0] in (1142,1143),e
                else:raise AssertionError("unexpected write privilege "+table)
    # The owner seeded a password hash via CI script. The web account cannot
    # create users or change roles, passwords or physical verification flags.
    with patch.object(m,"open_db",side_effect=connect):
        c=client()
        first=post(c,"/api/v1/config/inverters",payload("fixture_a",1,1))
        assert first.status_code==201,first.get_data(as_text=True)
        aid=first.get_json()["device_id"]
        duplicate=post(c,"/api/v1/config/inverters",payload("fixture_b",2,1))
        assert duplicate.status_code==409,duplicate.get_data(as_text=True)
        second=post(c,"/api/v1/config/inverters",payload("fixture_b",2,2))
        assert second.status_code==201,second.get_data(as_text=True)
        bid=second.get_json()["device_id"]
        r=race([(f"/api/v1/config/inverters/{aid}",payload("fixture_a",1,3)),
                (f"/api/v1/config/inverters/{bid}",payload("fixture_b",2,3))])
        assert sorted(v[0] for v in r)==[200,409],r
        with connect() as db:
            with db.cursor() as cur:
                cur.execute("SELECT slave_id,gateway_ip,enabled FROM rakurs_device_settings ORDER BY device_id")
                saved=cur.fetchall()
                assert len({row["slave_id"] for row in saved})==2
                assert all(row["gateway_ip"]=="8.8.8.8" and not row["enabled"] for row in saved)
                cur.execute("SELECT COUNT(*) AS n FROM rakurs_samples")
                assert cur.fetchone()["n"]==0
        print("REAL_DB_LEAST_PRIVILEGE_CONFIG_AND_CONCURRENT_UNIT_ID=PASS",flush=True)
        # Simulate actual chunked WSGI input with no Content-Length.
        for size in (4097,65537):
            body=b'{"x":"'+b"a"*size+b'"}'
            result=c.post(f"/api/v1/config/inverters/{aid}",content_type="application/json",
                headers={"X-CSRF-Token":"fixture"},
                environ_overrides={"wsgi.input":io.BytesIO(body),"wsgi.input_terminated":True,"CONTENT_LENGTH":""})
            assert result.status_code==413,(size,result.status_code)
        print("CHUNKED_CONFIG_LIMIT=PASS",flush=True)
        stolen=c.get_cookie(COOKIE).value
        old=account()["session_version"]
        assert c.post("/logout",data={"csrf":"fixture"}).status_code==303
        assert account()["session_version"]==old+1
        replay=m.app.test_client();replay.set_cookie(COOKIE,stolen)
        assert replay.get("/api/v1/auth").status_code==401
        attacker=m.app.test_client()
        for _ in range(5):
            assert login(attacker,"203.0.113.9","wrong").status_code==401
        assert login(attacker,"203.0.113.9",LOGIN_PASSWORD).status_code==429
        real=m.app.test_client()
        assert login(real,"198.51.100.7",LOGIN_PASSWORD).status_code==303
        assert login(attacker,"203.0.113.9",LOGIN_PASSWORD).status_code==429
        print("REAL_DB_COOKIE_REVOCATION_AND_IP_SCOPED_LOCKOUT=PASS",flush=True)
        # CI fixture enrollment is created by the database owner, not web.
        import base64, os, tempfile
        from standalone import mfa
        key=base64.urlsafe_b64encode(b"fixture-only-mfa-key-32-bytes!!!!"[:32])
        with tempfile.TemporaryDirectory() as folder:
            file=Path(folder)/"mfa.key"
            file.write_bytes(key);file.chmod(0o600)
            with patch.dict(os.environ,{"RAKURS_ADMIN_MFA_REQUIRED":"1","RAKURS_MFA_KEY_FILE":str(file)}):
                assert real.get("/api/v1/auth").status_code==401
                def mfa_login(code, ip="198.51.100.8"):
                    c=m.app.test_client()
                    with c.session_transaction() as session:session["csrf"]="fixture"
                    response=c.post("/login",data={"csrf":"fixture","username":"admin","password":LOGIN_PASSWORD,"mfa_code":code},headers={"X-Real-IP":ip})
                    return c,response.status_code
                assert mfa_login("")[1]==401
                code=mfa.totp(b"fixture-only-totp-secret",int(time.time())//30)
                authenticated,result=mfa_login(code)
                assert result==303,result
                assert authenticated.get("/api/v1/auth").get_json()["mfa_verified"] is True
                assert mfa_login(code)[1]==401
                recovery="1"*32
                recovered,result=mfa_login(recovery)
                assert result==303,result
                assert recovered.get("/api/v1/auth").get_json()["mfa_verified"] is True
                assert mfa_login(recovery)[1]==401
                with connect() as db:
                    with db.cursor() as cur:
                        for table,column in [("rakurs_user_mfa","secret_ciphertext"),("rakurs_mfa_recovery","code_hash")]:
                            try:cur.execute(f"UPDATE {table} SET {column}={column} WHERE 1=0")
                            except pymysql.MySQLError as e:assert e.args[0] in (1142,1143),e
                            else:raise AssertionError("web may change MFA enrollment")
                print("REAL_DB_MFA_TOTP_REPLAY_RECOVERY_AND_REVOKED_LEGACY_SESSION=PASS",flush=True)
    print("SECURITY_DB_ENGINE="+info["version"],flush=True)

if __name__=="__main__":main()
