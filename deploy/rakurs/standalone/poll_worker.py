"""Fail-closed scheduled Modbus read collector for two commissioned Deye units.

Disabled by default. No FC05/06/15/16 and no inverter configuration writes.
Default: one bounded FC03/04 probe per verified device per interval.
Explicit raw-groups mode preserves independently verified raw replies.
Decode to dashboard signals is intentionally blocked until verified mapping.
"""
from __future__ import annotations

import argparse
import errno
import ipaddress
import os
import re
import secrets
import socket
import stat
import struct
import time
import logging
from datetime import datetime, timezone
from pathlib import Path

import pymysql

from .config_api import validate_ip
from .modbus_archive import persist
from .modbus_wire import crc16, verify_read
from .mysql_transport import mysql_tls_options, VerifiedTLSConnection
from . import persistent_rtu, capture_outbox

DB_HOST="192.168.5.30"
SCHEMA="rakurs"
LOG=logging.getLogger(__name__)
TRANSIENT_DB_CODES=frozenset({2002,2003,2006,2013,2055})
# Exact FC03 spans only: paired low/high words in one physical response.
POWER_SNAPSHOT_SPANS=frozenset({(650,10),(604,105)})
# Separate from the legacy supplemental-scan priority contract.
WIDE_PAIRED_SPANS=frozenset({(584,125)})
COUNTER_SNAPSHOT_SPAN=(500,43)


def counter_snapshot_approved(device):
    return (os.getenv("RAKURS_WIDE_COUNTERS_APPROVED")=="YES"
            and persistent_rtu.enabled and device["transport"]=="rtu_tcp"
            and int(device["slave_id"]) in (1,2))


def secret():
    path=os.environ.get("RAKURS_INGEST_PASSWORD_FILE")
    if not path:
        raise RuntimeError("Missing dedicated ingest password file")
    p=Path(path)
    st=p.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077 or st.st_uid!=os.geteuid():
        raise RuntimeError("Insecure ingest credential file")
    value=p.read_text(encoding="utf-8").rstrip("\r\n")
    if not value:
        raise RuntimeError("Empty ingest password")
    return value


def connect():
    user=os.environ.get("RAKURS_INGEST_DB_USER","")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,32}",user):
        raise RuntimeError("Dedicated ingest MySQL user required")
    tls=mysql_tls_options(require_verified=True)
    return VerifiedTLSConnection(
        host=DB_HOST,port=3306,database=SCHEMA,user=user,password=secret(),
        autocommit=True,charset="utf8mb4",cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=5,read_timeout=10,write_timeout=5,**tls)


def remaining_timeout(deadline):
    remaining=deadline-time.monotonic()
    if remaining<=0:
        raise socket.timeout("Modbus request deadline exceeded")
    return remaining


def recv_exact(sock,size,deadline=None):
    if size<1 or size>260:
        raise RuntimeError("Invalid response length")
    data=b""
    while len(data)<size:
        if deadline is not None:
            sock.settimeout(remaining_timeout(deadline))
        packet=sock.recv(size-len(data))
        if not packet:
            raise ConnectionError("Unexpected end of Modbus reply")
        data+=packet
    return data


def make_read(transport,slave,fc,address,count,tx=1,*,power_snapshot=False,wide_snapshot=False,counter_snapshot=False):
    if transport not in ("modbus_tcp","rtu_tcp") or type(slave) is not int or not 1<=slave<=247:
        raise ValueError("Unverified transport/slave")
    if fc not in (3,4) or type(address) is not int or type(count) is not int:
        raise ValueError("Only bounded FC03/FC04 reads")
    if power_snapshot and (fc!=3 or (address,count) not in POWER_SNAPSHOT_SPANS):
        raise ValueError("Unapproved power snapshot span")
    if wide_snapshot and (power_snapshot or transport!="rtu_tcp" or fc!=3
                          or (address,count) not in WIDE_PAIRED_SPANS):
        raise ValueError("Unapproved wide paired snapshot span")
    if counter_snapshot and (power_snapshot or wide_snapshot or transport!="rtu_tcp"
                             or fc!=3 or (address,count)!=COUNTER_SNAPSHOT_SPAN):
        raise ValueError("Unapproved wide counter snapshot span")
    maximum=125 if power_snapshot or wide_snapshot or counter_snapshot else 8
    if not 0<=address<=65535 or not 1<=count<=maximum or address+count>65536:
        raise ValueError("Out-of-range Modbus probe")
    pdu=struct.pack(">BHH",fc,address,count)
    if transport=="modbus_tcp":
        return struct.pack(">HHHB",tx,0,1+len(pdu),slave)+pdu
    raw=bytes([slave])+pdu
    return raw+crc16(raw).to_bytes(2,"little")


def poll_probe(config):
    host=validate_ip(config["gateway_ip"])
    if not host:
        raise RuntimeError("No gateway IP configured")
    allow=os.environ.get("RAKURS_ALLOWED_GATEWAY_IPS","")
    permitted={str(ipaddress.ip_address(x.strip())) for x in allow.split(",") if x.strip()}
    if host not in permitted:
        raise PermissionError("Gateway not in explicit operator allowlist")
    port=int(config["gateway_port"])
    if not 1<=port<=65535:
        raise ValueError("Invalid gateway port")
    transport=config["transport"]
    slave=int(config["slave_id"])
    fc=int(config["function_code"])
    addr=int(config["register_address"])
    count=int(config["register_count"])
    timeout=int(config["timeout_ms"])/1000
    if not .2<=timeout<=5:
        raise ValueError("Invalid Modbus timeout")
    wide_snapshot=config.get("wide_snapshot") is True
    if wide_snapshot and (os.getenv("RAKURS_WIDE_PAIRED_APPROVED")!="YES"
                          or not persistent_rtu.enabled or slave not in (1,2)):
        raise PermissionError("Wide paired capture not approved")
    counter_snapshot=config.get("counter_snapshot") is True
    if counter_snapshot and not counter_snapshot_approved(config):
        raise PermissionError("Wide counter capture not approved")
    request=make_read(transport,slave,fc,addr,count,
                      tx=secrets.randbelow(65535)+1,
                      power_snapshot=config.get("power_snapshot") is True,
                      wide_snapshot=wide_snapshot,counter_snapshot=counter_snapshot)
    persistent_rtu.admit(transport,addr,count)
    captured=datetime.now(timezone.utc).isoformat().replace("+00:00","Z")
    raw_reply=None
    status="ok"
    exception_code=None
    deadline=time.monotonic()+timeout
    stage="CONNECT"
    error_code=None
    try:
        scope = (persistent_rtu.socket_scope(transport,(host,port),deadline,socket.create_connection)
                 if persistent_rtu.enabled else
                 socket.create_connection((host,port),timeout=remaining_timeout(deadline)))
        with scope as sock:
            stage="SEND"
            sock.settimeout(remaining_timeout(deadline))
            sock.sendall(request)
            stage="RECEIVE"
            if transport=="modbus_tcp":
                header=recv_exact(sock,7,deadline)
                size=int.from_bytes(header[4:6],"big")
                if size not in (3, 3+count*2):
                    raise ValueError("Unexpected MBAP response length")
                raw_reply=header+recv_exact(sock,size-1,deadline)
                pdu=raw_reply[7:]
            else:
                prefix=recv_exact(sock,3,deadline)
                if prefix[1]==(fc|0x80):
                    raw_reply=prefix+recv_exact(sock,2,deadline)
                    pdu=raw_reply[1:-2]
                else:
                    byte_count=prefix[2]
                    if byte_count != count*2:
                        raise ValueError("RTU byte count mismatch")
                    raw_reply=prefix+recv_exact(sock,byte_count+2,deadline)
                    pdu=raw_reply[1:-2]
            if pdu[0]==(fc|0x80):
                status="exception"
                exception_code=pdu[1] if len(pdu)==2 else None
                words=[]
            else:
                if len(pdu)!=2+count*2 or pdu[0]!=fc or pdu[1]!=count*2:
                    raise ValueError("Read reply function/count mismatch")
                words=list(struct.unpack(">"+("H"*count),pdu[2:]))
            verify_read(
                transport="modbus-tcp" if transport=="modbus_tcp" else "gateway",
                wire_format="rtu" if transport=="rtu_tcp" else None,
                slave=slave,fc=fc,address=addr,count=count,status=status,
                request=request,response=raw_reply,words=words,bits=[],
                exception_code=exception_code)
    except socket.timeout:
        status="timeout"
        raw_reply=None
        words=[]
        error_code="TCP_"+stage+"_TIMEOUT"
    except OSError as exc:
        # Record only classified transport failures. A request ADU records
        # the attempted read, not proof that it reached the RS485 bus.
        # Never replay an ambiguous request; the next scheduled probe uses
        # a fresh socket and the existing commissioning/allowlist checks.
        network_codes={errno.ECONNRESET,errno.ECONNREFUSED,errno.ECONNABORTED,
                       errno.EPIPE,errno.ENOTCONN,errno.ENETUNREACH,
                       errno.EHOSTUNREACH,errno.ENETDOWN,errno.ETIMEDOUT}
        if not isinstance(exc,ConnectionError) and exc.errno not in network_codes:
            raise
        status="error"
        raw_reply=None
        words=[]
        exception_code=None
        error_code="TCP_"+stage+"_"+errno.errorcode.get(exc.errno,type(exc).__name__)
        LOG.warning("Modbus transport failure device=%s address=%d stage=%s code=%s",
                    config["device_key"],addr,stage,error_code)
    # Malformed protocol replies and unclassified local errors still fail closed.
    return {
        "device_key":config["device_key"],
        "poll_uid":"poll_"+secrets.token_hex(16),
        "observed_at_utc":captured,
        "quality":"good" if status=="ok" else "partial",
        "transport":"modbus-tcp" if transport=="modbus_tcp" else "gateway",
        "wire_format":"rtu" if transport=="rtu_tcp" else None,
        "slave_id":slave, "ingest_source":"rakurs_poll_worker",
        "frames":[{
            "sequence_no":1,"captured_at_utc":captured,
            "function_code":fc,"start_address":addr,
            "requested_count":count,"status":status,
            "words":words,"bits":[], "request_hex":request.hex(),
            "response_hex":raw_reply.hex() if raw_reply is not None else None,
            "exception_code":exception_code,
            "error_code":error_code
        }],
        "fields":[],"signals":[]
    }


def exclude_conflicting_buses(devices):
    """Fail closed when two physical units share ID or gateway framing."""
    grouped = {}
    for device in devices:
        key = (device["gateway_ip"], int(device["gateway_port"]))
        grouped.setdefault(key, []).append(device)
    blocked = set()
    for endpoint, members in grouped.items():
        modes = {d["transport"] for d in members}
        ids = [int(d["slave_id"]) for d in members]
        if len(modes) != 1 or len(ids) != len(set(ids)):
            blocked.add(endpoint)
    return [d for d in devices
            if (d["gateway_ip"], int(d["gateway_port"])) not in blocked]


def ready_devices(db):
    with db.cursor() as cur:
        cur.execute(
            "SELECT d.id,d.device_key,d.kind,c.transport,c.gateway_ip,"
            "c.gateway_port,c.slave_id,c.function_code,c.register_address,"
            "c.register_count,c.timeout_ms,pm.modbus_address,"
            "c.enabled,c.verified_connection,pm.member_kind,"
            "pm.member_verified,pm.transport_verified,d.serial_number "
            "FROM rakurs_device_settings AS c "
            "JOIN rakurs_devices AS d ON d.id=c.device_id "
            "JOIN rakurs_parallel_members AS pm ON pm.device_id=d.id "
            "JOIN rakurs_parallel_groups AS pg ON pg.id=pm.group_id "
            "WHERE c.enabled=1 AND c.verified_connection=1 "
            "AND pm.member_kind='physical' AND pm.member_verified=1 "
            "AND pm.transport_verified=1 AND d.kind='inverter' "
            "AND pg.group_key='deye_sun20k_parallel_shared_battery' "
            "AND pm.slot_no IN (1,2) ORDER BY pm.slot_no")
        items=cur.fetchall()
    valid=[]
    for item in items:
        try:
            host=validate_ip(item["gateway_ip"])
            allowed={x.strip() for x in os.getenv("RAKURS_ALLOWED_GATEWAY_IPS","").split(",")}
            if (item.get("kind") == "inverter" and
                    item.get("enabled") == 1 and item.get("verified_connection") == 1 and
                    item.get("member_kind") == "physical" and
                    item.get("member_verified") == 1 and
                    item.get("transport_verified") == 1 and
                    host in allowed and item["transport"] in ("modbus_tcp","rtu_tcp")
                    and 1 <= int(item["gateway_port"]) <= 65535 and
                    1 <= int(item["slave_id"]) <= 247 and
                    item["slave_id"]==item["modbus_address"] and
                    1<=int(item["register_count"])<=8):
                valid.append(item)
        except (ValueError,TypeError):
            continue
    # Sequential poller: never issue ambiguous requests to one RS485 bus.
    return exclude_conflicting_buses(valid)


def runtime(db,state,*,device=None,error=None,attempt=False,success=False):
    with db.cursor() as cur:
        cur.execute(
            "UPDATE rakurs_poll_runtime SET worker_heartbeat_utc=UTC_TIMESTAMP(6),"
            "state=COALESCE(%s,state),last_device_id=COALESCE(%s,last_device_id),"
            "last_error=CASE WHEN %s THEN NULL "
            "WHEN %s IS NOT NULL THEN %s ELSE last_error END,"
            "last_attempt_utc=IF(%s,UTC_TIMESTAMP(6),last_attempt_utc),"
            "last_success_utc=IF(%s,UTC_TIMESTAMP(6),last_success_utc) "
            "WHERE id=1",
            (state,device,bool(success or state=="disabled"),error,error,
             bool(attempt),bool(success)))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run",action="store_true")
    parser.add_argument("--raw-groups",action="store_true",
                        help="Opt-in candidate raw group capture; no decoded telemetry")
    args=parser.parse_args()
    if args.raw_groups and not args.run:
        parser.error("--raw-groups requires --run")
    if args.raw_groups and os.getenv("RAKURS_RAW_GROUP_CAPTURE_APPROVED")!="YES":
        raise PermissionError("Explicit raw group capture approval required")
    if not args.run:
        print("POLLER_PREFLIGHT=PASS")
        print("READ_FUNCTIONS=FC03,FC04")
        print("HARDWARE_COMMANDS=0 MYSQL_WRITES=0")
        return 0
    if os.getenv("RAKURS_POLL_COMMISSIONED")!="YES":
        raise RuntimeError("Physical channel commissioning required")
    if not os.getenv("RAKURS_ALLOWED_GATEWAY_IPS"):
        raise RuntimeError("Explicit gateway allowlist is empty")
    capture_groups=None
    if args.raw_groups:
        from .candidate_capture import capture_candidate_groups
        capture_groups=capture_candidate_groups
    mode = os.getenv("RAKURS_PERSISTENT_RTU_APPROVED", "NO")
    if mode not in ("YES", "NO"):
        raise ValueError("Invalid persistent RTU approval")
    if mode == "YES":
        persistent_rtu.activate()
        LOG.info("Persistent RTU transport enabled")
    try:
        with capture_outbox.session():
            return run_with_reconnect(capture_groups)
    finally:
        persistent_rtu.reset()


def run_with_reconnect(capture_groups):
    """Reconnect only on classified transient SQL transport failures.

    Never ping/reconnect inside a transaction or replay a Modbus request.
    If approved, recover the exact durable payload by UID and fingerprint
    before admitting new reads. Authentication and TLS
    failures, schema errors and integrity errors remain fatal.
    """
    delay=2
    while True:
        db=None
        try:
            db=connect()
            if capture_outbox.active is not None:
                capture_outbox.active.replay(db,ready_devices,persist)
            run_connected(db,capture_groups)
            return
        except (pymysql.err.OperationalError,pymysql.err.InterfaceError) as exc:
            code=exc.args[0] if exc.args else None
            # PyMySQL can report InterfaceError(0, "") after a transport
            # failure closes its socket (including during rollback).
            # Only recover that exact disconnected state, not an arbitrary
            # interface error or a failure before connection establishment.
            if isinstance(exc,pymysql.err.InterfaceError):
                if exc.args!=(0,"") or db is None or db.open:
                    raise
            elif code not in TRANSIENT_DB_CODES:
                raise
            LOG.warning("Collector DB transport interrupted (type=%s code=%s); retry in %ss",
                        type(exc).__name__,code,delay)
        finally:
            persistent_rtu.reset()
            if db is not None:
                try:
                    db.close()
                except (pymysql.MySQLError,OSError):
                    pass
        time.sleep(delay)
        delay=min(delay*2,60)


def manual_tick(db,capture_groups):
    """Serialize manual and periodic raw reads; do not replay interrupted jobs."""
    if capture_groups is None:
        return False
    try:
        with db.cursor() as cur:
            cur.execute("UPDATE rakurs_poll_manual SET worker_seen_utc=UTC_TIMESTAMP(6) WHERE id=1")
            cur.execute("SELECT request_id,device_id,state,requested_at_utc,UTC_TIMESTAMP(6) AS db_now_utc FROM rakurs_poll_manual WHERE id=1")
            job=cur.fetchone()
    except pymysql.MySQLError as error:
        if error.args and error.args[0] in (1142,1146):
            return False
        raise
    if not job or job["state"] not in ("queued","running"):
        return False
    token=job["request_id"]

    def finish(state,error=None):
        with db.cursor() as cur:
            cur.execute("UPDATE rakurs_poll_manual SET state=%s,last_error=%s,"
                        "finished_at_utc=UTC_TIMESTAMP(6) WHERE id=1 AND request_id=%s "
                        "AND state IN ('queued','running')",(state,error,token))

    def permit():
        with db.cursor() as cur:
            cur.execute("UPDATE rakurs_poll_manual SET worker_seen_utc=UTC_TIMESTAMP(6) WHERE id=1")
            cur.execute("SELECT state FROM rakurs_poll_manual WHERE id=1 AND request_id=%s",(token,))
            row=cur.fetchone()
        return bool(row and row["state"]=="running")

    if job["state"]=="running":
        finish("failed","WORKER_RESTARTED")
        return True
    stamp=job["requested_at_utc"]
    now=job.get("db_now_utc") or datetime.now(timezone.utc).replace(tzinfo=None)
    age=(now-stamp).total_seconds() if isinstance(stamp,datetime) else 999
    if not -30 < age <= 120:
        finish("failed","REQUEST_EXPIRED")
        return True
    with db.cursor() as cur:
        cur.execute("UPDATE rakurs_poll_manual SET state='running',"
                    "started_at_utc=UTC_TIMESTAMP(6) WHERE id=1 AND request_id=%s AND state='queued'",(token,))
        if cur.rowcount!=1:
            return True
    target=job["device_id"]
    devices=[d for d in ready_devices(db) if target is None or d["id"]==target]
    if len(devices)!=(2 if target is None else 1):
        finish("failed","NO_VERIFIED_GATEWAY")
        return True
    if capture_groups is None:
        finish("failed","RAW_GROUP_MODE_REQUIRED")
        return True
    ok=True
    for device in devices:
        if not permit():
            return True
        fresh=next((d for d in ready_devices(db) if d["id"]==device["id"]),None)
        if fresh is None:
            ok=False
            break
        try:
            result=capture_groups(db,fresh,permit=permit,heartbeat=lambda:runtime(
                db,"manual",device=fresh["id"],attempt=True))
            if result["state"]!="complete":
                ok=False
                break
            runtime(db,"manual",device=fresh["id"],success=True)
        except (OSError,ValueError,RuntimeError,PermissionError):
            ok=False
            break
    finish("complete" if ok else "failed",None if ok else "INCOMPLETE_MANUAL_CYCLE")
    return True


class FastPairedScheduler:
    """Cooperative fast lane; run only between fully archived requests.

    No concurrent sockets, catch-up burst, transaction replay or change to
    the configured background interval. A failed batch earns no credit.
    """
    def __init__(self, interval):
        self.interval=interval
        self.next_due=0.0
        self.counter_next_due=0.0
        self.hourly_last_attempt=None
        self.counter_credits={}
        self.power_credits={}
        self.recovery_pending=None
        self._pending_phase_q=None
        from .paired_capture import IdentityRefreshScheduler
        self.identity_refresh=IdentityRefreshScheduler()

    def tick_hourly_counters(self, db, *, now=None):
        """One admitted hourly attempt, only on the existing owner socket.

        The UTC boundary is a schedule label, never a measurement time.
        A late or failed capture is not retried as if it happened at HH:00.
        """
        if not self.interval or os.getenv("RAKURS_HOURLY_COUNTERS_APPROVED")!="YES":
            return None
        from .paired_capture import counter_pair_approved, capture_paired_snapshot, pair_identity
        stamp=now if now is not None else datetime.now(timezone.utc)
        boundary=stamp.replace(minute=0,second=0,microsecond=0)
        if (stamp-boundary).total_seconds()>=15 or (
                self.hourly_last_attempt is not None and boundary<=self.hourly_last_attempt):
            return None
        if persistent_rtu.quarantined():
            return None
        with db.cursor() as cur:
            cur.execute("SELECT enabled FROM rakurs_poll_settings WHERE id=1")
            switch=cur.fetchone()
        if not switch or not switch["enabled"]:
            return None
        devices=ready_devices(db)
        pair=pair_identity(devices)
        if pair is None or not counter_pair_approved(devices):
            return None
        # Reconnect/restart after an archived attempt must not generate
        # another boundary batch. An outbox replay precedes this check.
        pattern="v200h!_"+boundary.strftime("%Y%m%d%H")+"!_%"
        with db.cursor() as cur:
            cur.execute("SELECT id FROM rakurs_modbus_poll_runs "
                        "WHERE poll_uid LIKE %s ESCAPE '!' LIMIT 1",(pattern,))
            existing=cur.fetchone()
        if existing:
            self.hourly_last_attempt=boundary
            return None
        # Recheck the wall clock after DB admission. No catch-up after
        # the first 15 seconds; a partial physical batch remains archived.
        actual=datetime.now(timezone.utc) if now is None else now
        if not 0<=(actual-boundary).total_seconds()<15:
            return None
        self.hourly_last_attempt=boundary
        self.counter_credits={}
        started=time.monotonic()
        self.counter_next_due=started+30
        report=capture_paired_snapshot(db,devices,counters=True,hour_boundary=boundary,
            heartbeat=lambda did: runtime(db,"probing",device=did,attempt=True))
        if (report.get("layout")=="counters_v100" and report["state"]=="complete"
                and report["attempted"]==report["saved"]==report["good"]==2):
            self.counter_credits={ident[0]:(ident,started+30) for ident in pair}
            self.counter_next_due=max(self.counter_next_due,time.monotonic()+2)
        else:
            self.counter_next_due=time.monotonic()+30
        LOG.info("Hourly counter boundary %s report=%s",boundary.isoformat(),report)
        return report

    def power_credit(self, device_id):
        return self.power_credits.get(device_id)

    def counter_credit(self, device_id):
        return self.counter_credits.get(device_id)

    def reset_counters(self):
        self.counter_credits={}
        self.counter_next_due=0.0

    def tick_counters(self, db, devices):
        from .paired_capture import counter_pair_approved, capture_paired_snapshot, pair_identity
        if not self.interval or not counter_pair_approved(devices):
            self.reset_counters()
            return
        now=time.monotonic()
        if now<self.counter_next_due or persistent_rtu.quarantined():
            return
        self.counter_credits={}
        self.counter_next_due=now+30
        pair=pair_identity(devices)
        if pair is None:
            return
        report=capture_paired_snapshot(db,devices,counters=True,heartbeat=lambda did: runtime(
            db,"probing",device=did,attempt=True))
        if (report.get("layout")=="counters_v100" and report["state"]=="complete"
                and report["attempted"]==report["saved"]==report["good"]==2):
            self.counter_credits={ident[0]:(ident,now+30) for ident in pair}
            self.counter_next_due=max(self.counter_next_due,time.monotonic()+2)
        else:
            # Fall back to the established per-device schedule; do not burst retry.
            self.counter_next_due=time.monotonic()+30

    def tick_recovery(self, db):
        """Consume at most one independent read opportunity after a failed pair."""
        from .paired_capture import approved, wide_approved, pair_identity, capture_recovery_span
        expected,slot=self.recovery_pending
        if not self.interval or not approved() or not persistent_rtu.enabled:
            self.recovery_pending=None
            return
        if persistent_rtu.quarantined():
            return
        devices=ready_devices(db)
        self.recovery_pending=None
        if pair_identity(devices)!=expected or not wide_approved(devices):
            return
        try:
            result=capture_recovery_span(db,devices,slot,heartbeat=lambda did:runtime(
                db,"probing",device=did,attempt=True))
            LOG.info("Independent power recovery slot=%s state=%s",slot,result)
        finally:
            self.next_due=max(self.next_due,time.monotonic()+2)

    def tick(self, db):
        self.tick_hourly_counters(db)
        if self.recovery_pending is not None:
            self.tick_recovery(db)
            return {}
        # Keep the coupled behavior unless explicitly commissioned.
        independent=os.getenv("RAKURS_INDEPENDENT_COUNTER_CLOCK_APPROVED")=="YES"
        if self.interval and os.getenv("RAKURS_IDENTITY_REFRESH_APPROVED")=="YES":
            self.identity_refresh.tick(db,heartbeat=lambda did:runtime(db,"probing",device=did,attempt=True))
        else:
            self.identity_refresh.reset()
        credits=self.tick_power(db,independent=independent)
        if independent:
            if (self.interval
                    and os.getenv("RAKURS_PAIRED_COUNTERS_APPROVED")=="YES"
                    and time.monotonic()>=self.counter_next_due
                    and not persistent_rtu.quarantined()):
                from .paired_capture import pair_identity, counter_pair_approved
                devices=ready_devices(db)
                pair=pair_identity(devices)
                now=time.monotonic()
                if pair is None or not counter_pair_approved(devices):
                    self.reset_counters()
                elif all(self.power_credits.get(ident[0],(None,0))[0]==ident
                         and now<self.power_credits.get(ident[0],(None,0))[1]
                         for ident in pair):
                    self.tick_counters(db,devices)
            self.flush_pending_phase_q(db)
        return credits

    def flush_pending_phase_q(self, db, devices=None):
        pending=self._pending_phase_q
        self._pending_phase_q=None
        if pending is None or not self.interval or persistent_rtu.quarantined():
            return None
        expected,batch,power_started,deadline,slots,prev_deadline=pending
        if os.getenv("RAKURS_PAIRED_COUNTERS_APPROVED")=="YES":
            if self.counter_next_due<=time.monotonic():
                return None
            deadline=min(deadline,self.counter_next_due)
        if prev_deadline is not None and deadline<=prev_deadline:
            return None
        from .paired_capture import approved, wide_approved, pair_identity, capture_phase_q_companions
        if not approved():
            return None
        if devices is None:
            devices=ready_devices(db)
        if pair_identity(devices)!=expected or not wide_approved(devices):
            return None
        try:
            phase_q=capture_phase_q_companions(
                db,devices,batch=batch,power_started=power_started,
                deadline=deadline,slots=slots,
                heartbeat=lambda did: runtime(db,"probing",device=did,attempt=True))
        finally:
            self.next_due=max(self.next_due,time.monotonic()+2)
        LOG.info("Deferred phase Q companions batch=%s phase_q=%s",batch,phase_q)
        return phase_q

    def tick_power(self, db, *, independent=False):
        if not self.interval or time.monotonic()<self.next_due or persistent_rtu.quarantined():
            return {}
        from .paired_capture import approved, capture_paired_snapshot, pair_identity, complete_report
        started=time.monotonic()
        self.next_due=started+self.interval
        self.power_credits={}
        self._pending_phase_q=None
        if not approved():
            return {}
        devices=ready_devices(db)
        expected=pair_identity(devices)
        if expected is None:
            return {}
        # Optional Q companions use the existing commissioned short-read
        # range and only leftover time after the unmodified core batch.
        # Preserve the ordinary two-second background opportunity. When the
        # counter lane is due (now or mid-batch), run counters first and
        # attempt deferred Q only with the actual remaining budget.
        base_phase_q_deadline=started+self.interval-2.0
        defer_phase_q=False
        phase_q_deadline=base_phase_q_deadline
        if os.getenv("RAKURS_PAIRED_COUNTERS_APPROVED")=="YES":
            if self.counter_next_due<=started:
                defer_phase_q=True
                phase_q_deadline=None
            else:
                phase_q_deadline=min(phase_q_deadline,self.counter_next_due)
        try:
            report=capture_paired_snapshot(db,devices,heartbeat=lambda did: runtime(
                db,"probing",device=did,attempt=True),phase_q_deadline=phase_q_deadline)
        finally:
            # Even a slow or failed batch leaves a background opportunity.
            self.next_due=max(self.next_due,time.monotonic()+2)
        if complete_report(report):
            if report.get("layout")=="wide_v100":
                self.power_credits={ident[0]:(ident,started+self.interval) for ident in expected}
                if (isinstance(report.get("batch"),str)
                        and isinstance(report.get("power_started"),dict)
                        and set(report["power_started"])=={1,2}):
                    slots=()
                    prev_deadline=None
                    if defer_phase_q:
                        slots=(1,2)
                    elif phase_q_deadline is not None and phase_q_deadline<base_phase_q_deadline:
                        pq=report.get("phase_q") or {}
                        slots=tuple(d for d in (1,2) if pq.get(d)=="deadline")
                        prev_deadline=phase_q_deadline
                    if slots:
                        from .paired_capture import MAX_SECONDS
                        self._pending_phase_q=(
                            expected,report["batch"],dict(report["power_started"]),
                            min(started+MAX_SECONDS,base_phase_q_deadline),slots,prev_deadline)
            if not independent:
                if os.getenv("RAKURS_PAIRED_COUNTERS_APPROVED")=="YES":
                    self.tick_counters(db,devices)
                self.flush_pending_phase_q(db,devices)
            return {ident[0]:(ident,started+self.interval) for ident in expected}
        # The commissioned wide pair retains its canonical order. Only an
        # actual failed read that quarantined the socket earns one independent
        # opportunity for the other member, after the existing quiet period.
        if (report.get("layout")=="wide_v100" and report["state"] in ("partial","read_rejected")
                and report["attempted"]>0 and 0<=report["good"]<4
                and persistent_rtu.quarantined()):
            self.counter_credits={}
            self.recovery_pending=(expected,2 if report["good"]%2==0 else 1)
        return {}


def fast_paired_interval():
    raw=os.getenv("RAKURS_FAST_PAIRED_INTERVAL_SECONDS","0")
    if not re.fullmatch(r"(0|[1-9][0-9]?)",raw):
        raise ValueError("Invalid fast paired interval")
    value=int(raw)
    if value!=0 and not 10<=value<=60:
        raise ValueError("Fast paired interval must be 0 or 10-60 seconds")
    return value


def scheduled_background_order(devices, cycle_index):
    """Alternate the first device of automatic two-device sweeps.
    Never change the physical order of the paired captures.
    """
    if os.getenv("RAKURS_ALTERNATE_BACKGROUND_APPROVED")!="YES":
        return devices
    from .paired_capture import pair_identity
    if pair_identity(devices) is None:
        return devices
    return sorted(devices,key=lambda d:d["id"],reverse=bool(cycle_index%2))


def run_connected(db,capture_groups):
    last_run=0.0
    background_cycle=0
    fast=FastPairedScheduler(fast_paired_interval() if capture_groups is not None else 0)
    while True:
        fast.tick_hourly_counters(db)
        manual_tick(db,capture_groups)
        with db.cursor() as cur:
            cur.execute("SELECT enabled,interval_seconds "
                        "FROM rakurs_poll_settings WHERE id=1")
            cfg=cur.fetchone()
        if not cfg:
            raise RuntimeError("Polling configuration schema unavailable")
        if not bool(cfg["enabled"]):
            persistent_rtu.reset()
            runtime(db,"disabled")
            last_run=0.0
            fast.next_due=0.0
            fast.identity_refresh.reset()
            fast.reset_counters()
            fast.power_credits={}
            fast.recovery_pending=None
            background_cycle=0
        else:
            devices=ready_devices(db)
            fast_credits=fast.tick(db) if devices else {}
            if not devices:
                persistent_rtu.reset()
                fast.identity_refresh.reset()
                fast.reset_counters()
                fast.power_credits={}
                fast.recovery_pending=None
                runtime(db,"blocked",error="NO_VERIFIED_GATEWAY")
            elif persistent_rtu.quarantined():
                runtime(db,None)
            elif time.monotonic()-last_run >= int(cfg["interval_seconds"]):
                last_run=time.monotonic()
                failures=0
                completed=0
                interrupted=False
                # Only a completely archived paired batch earns a cycle-local
                # priority credit. No credit survives a restart or another cycle.
                credits=fast_credits
                if not fast.interval and capture_groups is not None and os.getenv("RAKURS_PAIRED_SNAPSHOT_APPROVED")=="YES":
                    from .paired_capture import capture_paired_snapshot, pair_identity, complete_report
                    expected_pair=pair_identity(devices)
                    paired=capture_paired_snapshot(db,devices,heartbeat=lambda did: runtime(
                        db,"probing",device=did,attempt=True))
                    if expected_pair is not None and complete_report(paired):
                        expires=last_run+min(60,int(cfg["interval_seconds"]))
                        credits={ident[0]:(ident,expires) for ident in expected_pair}
                ordered=scheduled_background_order(devices,background_cycle) if capture_groups is not None else devices
                background_cycle+=1
                for device in ordered:
                    # Re-read enabled switch before EVERY hardware request.
                    with db.cursor() as cur:
                        cur.execute("SELECT enabled FROM rakurs_poll_settings WHERE id=1")
                        switch=cur.fetchone()
                    if not switch or not switch["enabled"]:
                        interrupted=True
                        break
                    # Device-level disable/config changes must also be
                    # enforced immediately before the network request.
                    fresh=next((d for d in ready_devices(db)
                                if d["id"]==device["id"]),None)
                    if fresh is None:
                        failures+=1
                        continue
                    runtime(db,"probing",device=fresh["id"],attempt=True)
                    try:
                        if capture_groups is not None:
                            credit=credits.get(fresh["id"])
                            options={"paired_credit":credit} if credit is not None else {}
                            if fast.interval:
                                options["checkpoint"]=lambda: fast.tick(db)
                                if os.getenv("RAKURS_PAIRED_COUNTERS_APPROVED")=="YES":
                                    options["counter_credit"]=lambda did=fresh["id"]: fast.counter_credit(did)
                                if os.getenv("RAKURS_COVERAGE_DEDUP_APPROVED")=="YES":
                                    options["power_credit"]=lambda did=fresh["id"]: fast.power_credit(did)
                            result=capture_groups(db,fresh,heartbeat=lambda: runtime(
                                db,"probing",device=fresh["id"],attempt=True),**options)
                            if result["state"]=="disabled":
                                interrupted=True
                                break
                            ok=result["state"]=="complete"
                        else:
                            payload=poll_probe(fresh)
                            result=(capture_outbox.active.archive(db,payload,fresh,persist)
                                    if capture_outbox.active is not None else persist(db,payload))
                            ok=result["status"]=="saved" and payload["quality"]=="good"
                        if ok:
                            completed+=1
                            runtime(db,"probing",device=device["id"],success=True)
                        else:
                            failures+=1
                            runtime(db,"error",device=device["id"],error="READ_UNSUCCESSFUL")
                    except (OSError,ValueError,RuntimeError,PermissionError) as error:
                        failures+=1
                        runtime(db,"error",device=device["id"],
                                error=type(error).__name__[:96])
                if interrupted:
                    persistent_rtu.reset()
                    runtime(db,"disabled")
                elif failures or completed!=len(devices):
                    runtime(db,"error",error="INCOMPLETE_POLL_CYCLE")
                else:
                    runtime(db,"active")
            else:
                # Heartbeat must not overwrite a failed cycle.
                runtime(db,None)
        time.sleep(2)


if __name__=="__main__":
    main()
