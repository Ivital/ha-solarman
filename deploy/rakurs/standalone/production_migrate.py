"""Site-specific, additive DBA migration; no generated telemetry or new devices."""
import argparse
import os
from pathlib import Path
import secrets
import stat

from .commission_production_pair import connect,EXPECTED
from .mysql_transport import VerifiedTLSConnection,mysql_tls_options
import pymysql

HERE=Path(__file__).resolve().parent
CONFIG=Path("/etc/rakurs-decoder")
PASSWORD=CONFIG/"mysql_password"
MIGRATIONS=("manual_poll_schema.sql","production_register_inventory.sql",
            "raw_register_events_schema.sql","verified_decode_schema.sql")

def run_sql(cur,name):
    # These release-controlled DDL files contain simple statements, no
    # procedures or semicolons embedded in string literals.
    source="\n".join(line for line in (HERE/name).read_text().splitlines()
                     if not line.lstrip().startswith("--"))
    for statement in source.split(";"):
        if statement.strip():
            cur.execute(statement)
            if cur.description:
                cur.fetchall()

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply",action="store_true")
    args=ap.parse_args()
    if not args.apply:
        print("PRODUCTION_MIGRATION_PREFLIGHT=PASS")
        return
    if os.geteuid()!=0:
        raise PermissionError("Run through reviewed root deployment")
    import pwd
    user=pwd.getpwnam("rakurs-decoder")
    config_stat=CONFIG.lstat()
    assert stat.S_ISDIR(config_stat.st_mode) and config_stat.st_uid==0
    assert config_stat.st_gid==user.pw_gid and config_stat.st_mode&0o027==0
    db=connect()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT DATABASE() AS schema_name")
            assert cur.fetchone()["schema_name"]=="rakurs"
            cur.execute("SELECT id,device_key,serial_number FROM rakurs_devices ORDER BY id")
            pair=cur.fetchall()
            assert {r["id"]:r["serial_number"] for r in pair}==EXPECTED
            assert all(r["device_key"]==f'deye_inverter_{r["id"]}' for r in pair)
            cur.execute("SELECT enabled FROM rakurs_poll_settings WHERE id=1")
            assert cur.fetchone()["enabled"]==0
            cur.execute("SELECT User,Host FROM mysql.user WHERE User IN ('rakurs_web','rakurs_ingest','rakurs_decoder')")
            accounts={(r["User"],r["Host"]) for r in cur.fetchall()}
            assert {("rakurs_web","192.168.5.31"),("rakurs_ingest","192.168.5.31")}<=accounts
            assert not any(u=="rakurs_decoder" for u,h in accounts),"Existing decoder account: inspect, do not rotate automatically"
            assert not PASSWORD.exists() and not PASSWORD.is_symlink()
            for table in ("rakurs_samples","rakurs_modbus_field_samples","rakurs_modbus_poll_runs",
                          "rakurs_modbus_register_samples","rakurs_modbus_bit_samples"):
                cur.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE quality IN ('generated','simulated') OR ingest_source IN ('rakurs_preview_history','rakurs_consistent_generated_v3','rakurs_parallel_sim_seed_v1','rakurs_demo_one_shot')")
                assert cur.fetchone()["n"]==0,table
            # MySQL DDL commits implicitly. Never attempt destructive rollback.
            for name in MIGRATIONS:
                run_sql(cur,name)
                db.commit()
                print("MIGRATION_APPLIED="+name,flush=True)
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_modbus_register_inventory")
            assert cur.fetchone()["n"]==1280
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_modbus_fields")
            assert cur.fetchone()["n"]==624
            cur.execute("SELECT COUNT(*) AS n FROM rakurs_signals")
            assert cur.fetchone()["n"]==316
            password=secrets.token_urlsafe(48)
            # Write protected credential before provisioning; if the DB stage
            # fails, keep it for explicit operator reconciliation.
            fd=os.open(PASSWORD,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            with os.fdopen(fd,"w") as stream:
                os.fchown(stream.fileno(),user.pw_uid,user.pw_gid)
                stream.write(password+"\n")
                stream.flush()
                os.fsync(stream.fileno())
            cur.execute("CREATE USER 'rakurs_decoder'@'192.168.5.31' IDENTIFIED BY %s REQUIRE SSL",(password,))
            run_sql(cur,"verified_decode_grants.sql")
            db.commit()
        check=VerifiedTLSConnection(host="192.168.5.30",port=3306,database="rakurs",
              user="rakurs_decoder",password=password,autocommit=True,
              cursorclass=pymysql.cursors.DictCursor,**mysql_tls_options(require_verified=True))
        try:
            with check.cursor() as cur:
                cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1")
                assert cur.fetchone() is not None
                cur.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
                assert cur.fetchone()["Value"]
        finally:
            check.close()
        print("PRODUCTION_MIGRATIONS=PASS")
        print("DECODER_TLS_ACCOUNT=PASS")
        print("DECODER_BINDINGS_NOT_AUTO_APPROVED=YES")
    except BaseException:
        db.rollback()
        print("MIGRATION_FAILED: additive DDL/account changes may persist; inspect before rerun",flush=True)
        raise
    finally:
        db.close()

if __name__=="__main__":main()
