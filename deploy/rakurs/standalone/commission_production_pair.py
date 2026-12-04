"""Verify real serials, commission existing IDs 1/2, and optionally enable polling.

Invoked as DBA after stopping the existing poller. No new device identities,
no synthetic history, no write commands to equipment. Uses the same wire probe.
"""
import argparse
import getpass
import json
import os
import sys
import pymysql
from .mysql_transport import VerifiedTLSConnection,mysql_tls_options
from .poll_worker import poll_probe
from .modbus_archive import normalize

EXPECTED={1:"2603200763",2:"2509010154"}
HOST="192.168.89.106"
PORT=50006

def connect():
    print("MySQL DBA username [Ivital]: ",end="",file=sys.stderr,flush=True)
    with open("/dev/tty","r") as tty:
        user=tty.readline().strip() or "Ivital"
    return VerifiedTLSConnection(host="192.168.5.30",port=3306,database="rakurs",
        user=user,password=getpass.getpass("MySQL DBA password: "),autocommit=False,
        charset="utf8mb4",cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=7,read_timeout=60,write_timeout=60,**mysql_tls_options(require_verified=True))

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--enable",action="store_true")
    args=ap.parse_args()
    db=connect()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT id,device_key,serial_number FROM rakurs_devices ORDER BY id")
            devices=cur.fetchall()
            assert {d["id"]:d["serial_number"] for d in devices}==EXPECTED
            for d in devices:
                assert d["device_key"]==f'deye_inverter_{d["id"]}'
            cur.execute("SELECT enabled FROM rakurs_poll_settings WHERE id=1 FOR UPDATE")
            assert not cur.fetchone()["enabled"],"Stop automatic polling first"
            cur.execute("SELECT d.id,pm.slot_no,pm.member_kind,c.slave_id,c.gateway_ip,c.gateway_port,c.transport "
                        "FROM rakurs_devices d JOIN rakurs_parallel_members pm ON pm.device_id=d.id "
                        "JOIN rakurs_device_settings c ON c.device_id=d.id ORDER BY d.id FOR UPDATE")
            pair=cur.fetchall()
            assert len(pair)==2
            os.environ["RAKURS_ALLOWED_GATEWAY_IPS"]=HOST
            for row in pair:
                did=row["id"]
                assert row["slot_no"]==row["slave_id"]==did and row["member_kind"] in ("archive","physical")
                assert row["gateway_ip"]==HOST and row["gateway_port"]==PORT and row["transport"]=="rtu_tcp"
                item=normalize(poll_probe(dict(device_key=f"deye_inverter_{did}",gateway_ip=HOST,
                    gateway_port=PORT,transport="rtu_tcp",slave_id=did,function_code=3,
                    register_address=0,register_count=8,timeout_ms=2500)))
                frame=item["frames"][0]
                assert item["quality"]=="good" and frame["status"]=="ok"
                serial=b"".join(w.to_bytes(2,"big") for w in frame["words"][3:8]).decode("ascii")
                assert serial==EXPECTED[did],(did,serial)
                print(f"PHYSICAL_IDENTITY=PASS ID={did} SERIAL={serial}",flush=True)
            for did in EXPECTED:
                cur.execute("UPDATE rakurs_parallel_members SET member_kind='physical',modbus_address=%s,"
                            "member_verified=1,transport_verified=1 WHERE device_id=%s AND slot_no=%s",
                            (did,did,did))
                cur.execute("UPDATE rakurs_device_settings SET enabled=1,verified_connection=1,"
                            "function_code=3,register_address=0,register_count=8,timeout_ms=2500,"
                            "updated_at_utc=UTC_TIMESTAMP(6) WHERE device_id=%s",(did,))
                cur.execute("UPDATE rakurs_devices SET commissioned_at_utc=COALESCE(commissioned_at_utc,"
                            "UTC_TIMESTAMP(6)) WHERE id=%s",(did,))
            if args.enable:
                cur.execute("UPDATE rakurs_poll_settings SET enabled=1,interval_seconds=60,"
                            "updated_at_utc=UTC_TIMESTAMP(6) WHERE id=1")
        db.commit()
        print("PHYSICAL_PAIR_COMMISSIONED=PASS")
        print("AUTOMATIC_POLLING="+("ENABLED" if args.enable else "DISABLED"))
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()

if __name__=="__main__":main()
