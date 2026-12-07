"""Opt-in, single-owner RTU-over-TCP session for the scheduled collector.

No pipelining, automatic request replay, protocol conversion, or equipment I/O
at import time. A fault invalidates the socket and imposes a bounded quiet
period before any new request; this reduces (not eliminates) stale RTU replies.
"""
from contextlib import contextmanager
import logging
import select
import socket
import threading
import time

LOG = logging.getLogger(__name__)
QUIET_SECONDS = 5.0
MAX_IDLE_SECONDS = 120.0


class ProbeDeferred(RuntimeError):
    """Local admission refusal: no Modbus request was sent."""


class PersistentRTU:
    def __init__(self, *, clock=time.monotonic, readable=None):
        self.clock = clock
        self.readable = readable or self._readable
        self.sock = None
        self.endpoint = None
        self.last_used = None
        self.quiet_until = 0.0
        self.lock = threading.Lock()

    @staticmethod
    def _readable(sock):
        ready, _, exceptional = select.select([sock], [], [sock], 0)
        return bool(ready or exceptional)

    def close(self):
        sock, self.sock = self.sock, None
        self.endpoint = None
        self.last_used = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                LOG.warning("RTU socket close failed")

    def fault(self, exc):
        LOG.warning("Persistent RTU session invalidated: %s; quiet period %.1fs",
                    type(exc).__name__, QUIET_SECONDS)
        self.close()
        self.quiet_until = max(self.quiet_until, self.clock() + QUIET_SECONDS)

    @contextmanager
    def session(self, endpoint, deadline, factory):
        if not self.lock.acquire(blocking=False):
            raise RuntimeError("Concurrent RTU transaction prohibited")
        try:
            if self.clock() < self.quiet_until:
                raise ProbeDeferred("RTU post-fault quiet period")
            try:
                if self.sock is not None and (
                    self.endpoint != endpoint or self.clock() - self.last_used >= MAX_IDLE_SECONDS
                ):
                    self.close()
                if self.sock is not None and self.readable(self.sock):
                    # EOF, unsolicited bytes, or a socket error between
                    # requests are all ambiguous. Never send on that stream.
                    raise ConnectionError("Unexpected idle RTU stream data or closure")
                if self.sock is None:
                    remaining = deadline - self.clock()
                    if remaining <= 0:
                        raise socket.timeout("RTU connect deadline exceeded")
                    self.sock = factory(endpoint, timeout=remaining)
                    self.endpoint = endpoint
                    self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                    self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    for name, value in (("TCP_KEEPIDLE", 30), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 3)):
                        option = getattr(socket, name, None)
                        if option is not None:
                            self.sock.setsockopt(socket.IPPROTO_TCP, option, value)
                    LOG.info("Persistent RTU session opened")
                yield self.sock
                self.last_used = self.clock()
            except BaseException as exc:
                self.fault(exc)
                raise
        finally:
            self.lock.release()


# Shared module object even when poll_worker is started with python -m and
# capture modules import standalone.poll_worker by its canonical name.
collector_session = PersistentRTU()
enabled = False


def activate():
    global enabled
    enabled = True


def reset():
    collector_session.close()


def quarantined(transport="rtu_tcp"):
    return enabled and transport=="rtu_tcp" and collector_session.clock()<collector_session.quiet_until


def extended_deferred(transport):
    # Commissioning guard: optional >=10000 probes have no confirmed good
    # responses in the physical audit. Retain inventory and legacy mode;
    # re-enable discovery only in a separately admitted maintenance window.
    return enabled and transport=="rtu_tcp"


def admit(transport, address, count):
    if extended_deferred(transport) and address+count>10000:
        raise ProbeDeferred("Extended RTU discovery deferred during persistent capture")
    if quarantined(transport):
        raise ProbeDeferred("RTU post-fault quiet period")


@contextmanager
def socket_scope(transport, endpoint, deadline, factory):
    if enabled and transport == "rtu_tcp":
        with collector_session.session(endpoint, deadline, factory) as sock:
            yield sock
    else:
        if enabled:
            reset()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise socket.timeout("Modbus request deadline exceeded")
        with factory(endpoint, timeout=remaining) as sock:
            yield sock
