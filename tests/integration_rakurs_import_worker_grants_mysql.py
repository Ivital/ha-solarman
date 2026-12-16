"""Verify all three import accounts with real MySQL SHOW GRANTS in disposable CI."""
from pathlib import Path
import os
import re
import secrets
import sys

import pymysql

import rakurs_import_credentials_probe as probe

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
PORT=int(os.environ["RAKURS_TEST_MYSQL_PORT"])
ROOT_PASSWORD=os.environ["RAKURS_TEST_MYSQL_PASSWORD"]


def connect(user,password,dict_cursor=False):
    return pymysql.connect(host="127.0.0.1",port=PORT,user=user,password=password,
        database="rakurs",autocommit=True,connect_timeout=5,read_timeout=10,write_timeout=10,
        cursorclass=pymysql.cursors.DictCursor if dict_cursor else pymysql.cursors.Cursor,
        ssl={"check_hostname":False})


def main():
    passwords={mode:secrets.token_hex(24) for mode in probe.EXPECTED}
    with connect("root",ROOT_PASSWORD) as root:
        with root.cursor() as c:
            for mode,password in passwords.items():
                user="rakurs_import_"+mode
                c.execute("CREATE USER '"+user+"'@'%%' IDENTIFIED BY %s REQUIRE SSL",(password,))
            for name in ("import_worker_grants.sql","import_job_api_grants.sql"):
                source=(ROOT/"deploy/rakurs/standalone"/name).read_text()
                for statement in re.findall(r"^GRANT [\s\S]*?;",source,re.M):
                    c.execute(statement.replace("@'192.168.5.31'","@'%'"))
    probe.HOST="%"
    for mode,password in passwords.items():
        with connect("rakurs_import_"+mode,password,dict_cursor=mode=="api") as db:
            probe.verify(db,mode)
            with db.cursor() as c:
                try:
                    c.execute("SELECT * FROM rakurs_import_batches LIMIT 0")
                except pymysql.MySQLError as exc:
                    assert exc.args[0] in (1142,1143),exc
                else:
                    raise AssertionError("Unexpected batch access")
        print("DISPOSABLE_IMPORT_GRANTS_"+mode.upper()+"=PASS")


if __name__=="__main__":
    main()
