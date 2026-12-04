"""Bounded supplementary raw FC03 discovery and recurring capture.

Generated address ranges from register-reference-v1053.json (union).
The core capture stays independent. Never decode or synthesize words.
Each invocation uses the same sequential worker and rechecks admission.
"""
from collections import deque
from time import monotonic
import os
import logging

from .poll_worker import poll_probe, ready_devices
from .modbus_archive import persist
from .register_decoder import plan_candidate_reads

LOG = logging.getLogger(__name__)
CATALOG_RANGES = (
    (0, 36),
    (59, 430),
    (480, 493),
    (499, 560),
    (583, 730),
    (738, 739),
    (800, 800),
    (1000, 1007),
    (1012, 1018),
    (1024, 1024),
    (1030, 1030),
    (1036, 1050),
    (1100, 1101),
    (1104, 1114),
    (1117, 1121),
    (10000, 10083),
    (10085, 10086),
    (10088, 10088),
    (10092, 10101),
    (10108, 10121),
    (10123, 10124),
    (10126, 10126),
    (10130, 10139),
    (10146, 10159),
    (10161, 10162),
    (10164, 10164),
    (10168, 10177),
    (10184, 10197),
    (10199, 10200),
    (10202, 10202),
    (10206, 10215),
    (10222, 10235),
    (10237, 10238),
    (10240, 10240),
    (10244, 10253),
    (10260, 10273),
    (10275, 10276),
    (10278, 10278),
    (10282, 10291),
    (10298, 10311),
    (10313, 10314),
    (10316, 10316),
    (10320, 10329),
    (10336, 10349),
    (10351, 10352),
    (10354, 10354),
    (10358, 10367),
    (10374, 10387),
    (10389, 10390),
    (10392, 10392),
    (10396, 10405),
    (10412, 10425),
    (10427, 10428),
    (10430, 10430),
    (10434, 10443),
    (10450, 10463),
    (10465, 10466),
    (10468, 10468),
    (10472, 10481),
    (10488, 10501),
    (10503, 10504),
    (10506, 10506),
    (10510, 10519),
    (10526, 10539),
    (10541, 10542),
    (10544, 10544),
    (10548, 10557),
    (10564, 10577),
    (10579, 10580),
    (10582, 10582),
    (10586, 10595),
    (10602, 10615),
    (10617, 10618),
    (10620, 10620),
    (10624, 10633),
    (10640, 10653),
    (10655, 10656),
    (10658, 10658),
    (10662, 10671),
    (10678, 10691),
    (10693, 10694),
    (10696, 10696),
    (10700, 10709),
    (10716, 10729),
    (10731, 10732),
    (10734, 10734),
    (10738, 10747),
    (10754, 10767),
    (10769, 10770),
    (10772, 10772),
    (10776, 10785),
    (20000, 20010),
)
SOURCE = "rakurs_full_scan"
# A singleton which failed is retried later, not permanently classified absent.
RETRY_SECONDS = 3600
MAX_REQUESTS = 32
MAX_SECONDS = 12
_STATES = {}


def catalog_addresses():
    return {a for lo, hi in CATALOG_RANGES for a in range(lo, hi + 1)}


def supplemental_plan():
    core = {a for g in plan_candidate_reads()["requests"] if g["function_code"] == 3
            for a in range(g["start_address"], g["start_address"] + g["register_count"])}
    addresses = sorted(catalog_addresses() - core)
    groups = []
    for address in addresses:
        if groups and address == groups[-1][0] + groups[-1][1] and groups[-1][1] < 8:
            start, count = groups[-1]
            groups[-1] = (start, count + 1)
        else:
            groups.append((address, 1))
    return groups


def identity(d):
    return (d["id"], d["device_key"], d["gateway_ip"], int(d["gateway_port"]),
            d["transport"], int(d["slave_id"]), int(d["timeout_ms"]))


class Sweep:
    def __init__(self):
        self.queue = deque((a, n, 0.0) for a, n in supplemental_plan())
        self.observed = set()
        self.attempted = set()

    def next(self, now):
        for _ in range(len(self.queue)):
            a, n, after = self.queue.popleft()
            if after <= now:
                return a, n
            self.queue.append((a, n, after))
        return None

    def result(self, start, count, status, code, now):
        self.attempted.update(range(start, start + count))
        if status == "ok":
            self.observed.update(range(start, start + count))
            self.queue.append((start, count, now))
        elif count > 1 and (status == "timeout" or (status == "exception" and code == 2)):
            half = count // 2
            self.queue.append((start, half, now))
            self.queue.append((start + half, count - half, now))
        else:
            self.queue.append((start, count, now + RETRY_SECONDS))


def capture_supplemental(db, device, *, deadline, permit, heartbeat=None):
    if (os.getenv("RAKURS_POLL_COMMISSIONED") != "YES" or
            os.getenv("RAKURS_RAW_GROUP_CAPTURE_APPROVED") != "YES" or
            os.getenv("RAKURS_FULL_REGISTER_SCAN_APPROVED") != "YES"):
        return None
    ident = identity(device)
    # Discard stale state when the registered endpoint or serial slot changes.
    for old in list(_STATES):
        if old[0] == ident[0] and old != ident:
            del _STATES[old]
    state = _STATES.setdefault(ident, Sweep())
    limit = min(deadline, monotonic() + MAX_SECONDS)
    attempted = saved = failures = consecutive = 0
    while attempted < MAX_REQUESTS and consecutive < 3:
        if not permit():
            break
        fresh = next((d for d in ready_devices(db) if d["id"] == device["id"]), None)
        if fresh is None or identity(fresh) != ident:
            break
        if (os.getenv("RAKURS_POLL_COMMISSIONED") != "YES" or
                os.getenv("RAKURS_RAW_GROUP_CAPTURE_APPROVED") != "YES" or
                os.getenv("RAKURS_FULL_REGISTER_SCAN_APPROVED") != "YES"):
            break
        if monotonic() + int(fresh["timeout_ms"]) / 1000 > limit:
            break
        group = state.next(monotonic())
        if group is None:
            break
        address, count = group
        attempted += 1
        try:
            if heartbeat is not None:
                heartbeat()
            if monotonic() + int(fresh["timeout_ms"]) / 1000 > limit:
                state.queue.appendleft((address, count, 0.0))
                break
            payload = poll_probe(dict(fresh, function_code=3,
                register_address=address, register_count=count))
            frame = payload["frames"][0]
            if (payload["device_key"] != fresh["device_key"] or
                    payload["slave_id"] != int(fresh["slave_id"]) or
                    len(payload["frames"]) != 1 or payload["fields"] or payload["signals"] or
                    frame["function_code"] != 3 or frame["start_address"] != address or
                    frame["requested_count"] != count):
                raise ValueError("Unexpected supplemental frame identity")
            # Keep real failure frames as diagnostics; never synthesize samples.
            payload = dict(payload, ingest_source=SOURCE)
            receipt = persist(db, payload)
            if receipt["status"] != "saved":
                raise ValueError("Supplemental capture not saved")
            status = frame["status"]
            state.result(address, count, status, frame.get("exception_code"), monotonic())
            if status == "ok" and payload["quality"] == "good":
                saved += 1
                consecutive = 0
            else:
                failures += 1
                consecutive += 1
        except (OSError, ValueError, RuntimeError) as exc:
            # Do not treat an invalid wire reply as an unsupported address.
            state.queue.append((address, count, monotonic() + RETRY_SECONDS))
            failures += 1
            consecutive += 1
            LOG.warning("Supplemental read rejected device=%s address=%d count=%d error=%s",
                        device["device_key"], address, count, type(exc).__name__)
    report = {"attempted_groups": attempted, "saved_groups": saved,
              "failed_groups": failures, "observed_addresses": len(state.observed),
              "attempted_addresses": len(state.attempted),
              "planned_addresses": sum(n for _, n in supplemental_plan())}
    LOG.info("Supplemental register coverage device=%s %s", device["device_key"], report)
    return report
