"""Independent, bounded replay of archived physical Modbus reads.

No socket to equipment. Checkpoint and decoded evidence commit together.
Only enabled, device-specific mappings are eligible. Raw data stays intact
on any decoder failure. A DBA may reset the checkpoint for explicit replay.
"""
import argparse
from datetime import timedelta
import logging
import os
from pathlib import Path
import stat
import time
import pymysql
from .mysql_transport import VerifiedTLSConnection, mysql_tls_options
from .modbus_wire import verify_read
from .verified_decode import decode_binding, write_decoded_frame, parse_json, DecodeError, binding_span

LOG=logging.getLogger(__name__)
SOURCE_SQL="('rakurs_poll_worker','rakurs_full_scan')"
BATCH=64
RETRY_CODES=frozenset({1205,1213,2002,2003,2006,2013,2055})
RETRY_DELAYS=(1,2,4,8)
MIN_RETRY_BATCH=8
ACTIVE_WAIT_SECONDS=1
MAX_IDLE_WAIT_SECONDS=5


def next_wait(read, idle_wait):
    """Bound idle SQL polling; drain full batches without intentional delay.

    Reset backoff on any archived work, even when no field is eligible.
    This is scheduling only: retry, transaction and checkpoint are unchanged.
    """
    if type(read) is not int or not 0<=read<=BATCH:
        raise ValueError("Invalid decoder read count")
    if idle_wait not in (1,2,4,5):
        raise ValueError("Invalid decoder idle interval")
    if read==BATCH:
        return 0,ACTIVE_WAIT_SECONDS
    if read:
        return ACTIVE_WAIT_SECONDS,ACTIVE_WAIT_SECONDS
    return idle_wait,min(MAX_IDLE_WAIT_SECONDS,idle_wait*2)


def connect():
    path=Path(os.environ["RAKURS_DECODER_PASSWORD_FILE"])
    info=path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077:
        raise PermissionError("Unsafe decoder credentials")
    password=path.read_text(encoding="utf-8").rstrip("\r\n")
    if not password:
        raise ValueError("Empty decoder credential")
    return VerifiedTLSConnection(host="192.168.5.30",port=3306,database="rakurs",
        user="rakurs_decoder",password=password,autocommit=False,charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,connect_timeout=5,read_timeout=15,
        write_timeout=10,**mysql_tls_options(require_verified=True))


FRAME_SQL=("SELECT f.id AS frame_id,p.id AS poll_id,p.device_id,d.serial_number,"
    "p.slave_id,p.transport,p.quality,p.ingest_source,f.captured_at_utc,f.function_code,"
    "f.start_address,f.requested_count,f.status,f.request_bytes,f.response_bytes "
    "FROM rakurs_modbus_frames f JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id "
    "AND p.device_id=f.device_id JOIN rakurs_devices d ON d.id=p.device_id "
    "JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id ")


def verified_frame(cur,frame):
    if (frame["quality"]!="good" or frame["status"]!="ok" or
            frame["function_code"] not in (3,4) or frame["ingest_source"] not in
            ("rakurs_poll_worker","rakurs_full_scan")):
        raise DecodeError("Nonphysical or failed frame")
    cur.execute("SELECT register_address,raw_uint16,observed_at_utc,function_code,quality,ingest_source "
                "FROM rakurs_modbus_register_samples WHERE poll_id=%s AND frame_id=%s "
                "AND device_id=%s ORDER BY register_address",
                (frame["poll_id"],frame["frame_id"],frame["device_id"]))
    raw=cur.fetchall()
    if ([r["register_address"] for r in raw]!=list(range(frame["start_address"],
            frame["start_address"]+frame["requested_count"])) or any(
            r["observed_at_utc"]!=frame["captured_at_utc"] or
            r["function_code"]!=frame["function_code"] or r["quality"]!=frame["quality"] or
            r["ingest_source"]!=frame["ingest_source"] for r in raw)):
        raise DecodeError("Raw archive metadata mismatch")
    words=[r["raw_uint16"] for r in raw]
    verify_read(transport=frame["transport"],slave=frame["slave_id"],
        fc=frame["function_code"],address=frame["start_address"],count=frame["requested_count"],
        status="ok",request=bytes(frame["request_bytes"]),response=bytes(frame["response_bytes"]),
        words=words,bits=[],wire_format="rtu" if frame["transport"]=="gateway" else None)
    return dict(frame,words=words)


def identity_for(cur,frame,addresses):
    """Identity must be observed at or before the frame, not inferred later."""
    result={}
    seen={}
    stamp=frame["captured_at_utc"]
    for address in sorted(addresses):
        cur.execute("SELECT r.frame_id FROM rakurs_modbus_register_samples r "
                    "WHERE r.device_id=%s AND r.function_code=3 AND r.register_address=%s "
                    "AND r.observed_at_utc BETWEEN %s AND %s AND r.quality='good' "
                    "AND r.ingest_source IN "+SOURCE_SQL+" "
                    "ORDER BY r.observed_at_utc DESC,r.poll_id DESC,r.frame_id DESC LIMIT 1",
                    (frame["device_id"],address,stamp-timedelta(seconds=300),stamp))
        row=cur.fetchone()
        if not row:
            continue
        fid=row["frame_id"]
        if fid not in seen:
            cur.execute(FRAME_SQL+"WHERE f.id=%s",(fid,))
            source=cur.fetchone()
            if not source or source["device_id"]!=frame["device_id"] or source["slave_id"]!=frame["slave_id"]:
                raise DecodeError("Identity source mismatch")
            seen[fid]=verified_frame(cur,source)
        source=seen[fid]
        offset=address-source["start_address"]
        if not 0<=offset<len(source["words"]):
            raise DecodeError("Identity address mismatch")
        result[str(address)]=source["words"][offset]
    return result


def step(db, *, batch_size=BATCH):
    if type(batch_size) is not int or not 1<=batch_size<=BATCH:
        raise ValueError('Invalid decoder batch size')
    try:
        db.begin()
        with db.cursor() as cur:
            cur.execute("SELECT last_poll_id FROM rakurs_decoder_progress WHERE id=1 FOR UPDATE")
            position=cur.fetchone()
            if not position:
                raise DecodeError("Decoder migration missing")
            cur.execute("SELECT b.*,f.unit AS field_unit,s.unit AS signal_unit "
                        "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
                        "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
                        "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
                        "JOIN rakurs_parallel_members m ON m.device_id=d.id "
                        "WHERE b.enabled=1 AND d.kind='inverter' AND m.member_kind='physical' "
                        "AND m.member_verified=1 AND m.transport_verified=1")
            bindings=cur.fetchall()
            if not bindings:
                db.rollback()
                return 0,0
            cur.execute("SELECT id FROM rakurs_modbus_poll_runs WHERE id>%s ORDER BY id LIMIT %s",
                        (position["last_poll_id"],batch_size))
            ids=[r["id"] for r in cur.fetchall()]
            if not ids:
                db.rollback()
                return 0,0
            cur.execute(FRAME_SQL+"WHERE p.id IN ("+",".join(["%s"]*len(ids))+") "
                        "AND p.quality='good' AND f.status='ok' AND p.ingest_source IN "+SOURCE_SQL+
                        " AND f.function_code IN (3,4) ORDER BY p.id,f.sequence_no",tuple(ids))
            frames=cur.fetchall()
            written=0
            for raw in frames:
                candidates=[b for b in bindings if b["device_id"]==raw["device_id"] and
                    b["function_code"]==raw["function_code"] and
                    raw["start_address"]<=b["start_address"] and
                    b["start_address"]+binding_span(b)<=raw["start_address"]+raw["requested_count"]]
                if not candidates:
                    continue
                frame=verified_frame(cur,raw)
                addresses={int(k) for b in candidates for k in parse_json(b["identity_words_json"])}
                identity=identity_for(cur,frame,addresses)
                decoded=[(binding,decode_binding(binding,frame,identity))
                         for binding in candidates]
                written+=write_decoded_frame(db,frame,decoded)
            cur.execute("UPDATE rakurs_decoder_progress SET last_poll_id=%s,"
                        "updated_at_utc=UTC_TIMESTAMP(6) WHERE id=1",(ids[-1],))
        db.commit()
        return len(ids),written
    except BaseException:
        # A lost SQL socket can make rollback fail too. Keep the original
        # failure visible; the server rolls back an uncommitted transaction
        # on disconnect. Never change checkpoint outside the transaction.
        try:
            db.rollback()
        except pymysql.MySQLError as error:
            LOG.warning('Decoder rollback unavailable: %s code=%s',type(error).__name__,error.args[0] if error.args else None)
        raise


def transient(error):
    if isinstance(error,pymysql.err.OperationalError):
        return bool(error.args and error.args[0] in RETRY_CODES)
    return isinstance(error,pymysql.err.InterfaceError) and bool(error.args and error.args[0]==0)


def run_batch():
    """Retry only transient SQL failures, reconnecting from durable progress.

    An ambiguous commit is safe: next step rereads the locked checkpoint.
    Authentication, invalid bindings, and integrity failures remain fatal.
    """
    batch_size=BATCH
    for attempt in range(len(RETRY_DELAYS)+1):
        db=None
        try:
            db=connect()
            return step(db,batch_size=batch_size)
        except pymysql.MySQLError as error:
            if not transient(error) or attempt==len(RETRY_DELAYS):
                raise
            LOG.warning('Decoder transient SQL failure code=%s attempt=%s/%s next_batch=%s',
                        error.args[0] if error.args else None,attempt+1,len(RETRY_DELAYS)+1,
                        max(MIN_RETRY_BATCH,batch_size//2))
        finally:
            if db is not None:
                try:db.close()
                except pymysql.MySQLError as error:
                    LOG.warning('Decoder connection already unavailable on close: %s',type(error).__name__)
        batch_size=max(MIN_RETRY_BATCH,batch_size//2)
        time.sleep(RETRY_DELAYS[attempt])
    raise AssertionError('Unreachable decoder retry state')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run",action="store_true")
    parser.add_argument("--once",action="store_true")
    args=parser.parse_args()
    if not args.run and not args.once:
        print("DECODER_PREFLIGHT=PASS; MYSQL_WRITES=0; MODBUS_COMMANDS=0")
        return
    if os.getenv("RAKURS_DECODER_APPROVED")!="YES":
        raise PermissionError("Explicit decoder approval required")
    logging.basicConfig(level=logging.INFO)
    idle_wait=ACTIVE_WAIT_SECONDS
    while True:
        started=time.monotonic()
        read,written=run_batch()
        LOG.info("Decoder archived polls examined=%s fields written=%s elapsed_ms=%d",read,written,round((time.monotonic()-started)*1000))
        if args.once:
            return
        delay,idle_wait=next_wait(read,idle_wait)
        if delay:
            time.sleep(delay)


if __name__=="__main__":
    main()
