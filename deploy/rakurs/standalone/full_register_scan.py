"""Bounded supplementary raw FC03 discovery and recurring capture.

Generated address ranges from register-reference-v1053.json (union).
The core capture stays independent. Never decode or synthesize words.
Each invocation uses the same sequential worker and rechecks admission.
"""
from collections import deque
from time import monotonic
import os
import logging
import pymysql

from .poll_worker import (poll_probe, ready_devices, POWER_SNAPSHOT_SPANS,
                          COUNTER_SNAPSHOT_SPAN, counter_snapshot_approved)
from .modbus_archive import persist, normalize
from .register_decoder import plan_candidate_reads
from . import persistent_rtu, capture_outbox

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
# Status, relays and alarm/fault words, contiguous reads before the wide sweep.
# Identity first, then physically observed LV telemetry. Keep the slow
# catalog sweep separate; these values must not wait for a full sweep.
PRIORITY = ((0, 8), (11, 8), (19, 2), (586, 2), (672, 4),
            (500, 1), (552, 7), (102, 1), (590, 5), (220, 2), (529, 7), (536, 6), (210, 8), (218, 2))
# Try the narrow atomic load span first. Wide read failure is diagnostic only.
POWER_PRIORITY = ((650, 10), (604, 105))
# Preserve co-located multiword field layouts in a single response even
# when a base scan block boundary bisects a field. Distant words are not joined.
ATOMIC_SPANS = (
    (3, 5),
    (11, 5),
    (16, 3),
    (20, 2),
    (62, 3),
    (516, 2),
    (518, 2),
    (522, 2),
    (524, 2),
    (527, 2),
    (534, 2),
    (537, 2),
    (553, 2),
    (555, 4),
    (650, 7),
    (651, 7),
    (652, 7),
    (653, 7),
    (664, 5),
    (665, 5),
    (666, 5),
    (667, 5),
    (10032, 8),
    (10058, 2),
    (10060, 2),
    (10070, 8),
    (10096, 2),
    (10098, 2),
    (10108, 8),
    (10134, 2),
    (10136, 2),
    (10146, 8),
    (10172, 2),
    (10174, 2),
    (10184, 8),
    (10210, 2),
    (10212, 2),
    (10222, 8),
    (10248, 2),
    (10250, 2),
    (10260, 8),
    (10286, 2),
    (10288, 2),
    (10298, 8),
    (10324, 2),
    (10326, 2),
    (10336, 8),
    (10362, 2),
    (10364, 2),
    (10374, 8),
    (10400, 2),
    (10402, 2),
    (10412, 8),
    (10438, 2),
    (10440, 2),
    (10450, 8),
    (10476, 2),
    (10478, 2),
    (10488, 8),
    (10514, 2),
    (10516, 2),
    (10526, 8),
    (10552, 2),
    (10554, 2),
    (10564, 8),
    (10590, 2),
    (10592, 2),
    (10602, 8),
    (10628, 2),
    (10630, 2),
    (10640, 8),
    (10666, 2),
    (10668, 2),
    (10678, 8),
    (10704, 2),
    (10706, 2),
    (10716, 8),
    (10742, 2),
    (10744, 2),
    (10754, 8),
    (10780, 2),
    (10782, 2),
)
SOURCE = "rakurs_full_scan"
# A singleton which failed is retried later, not permanently classified absent.
RETRY_SECONDS = 3600
MAX_REQUESTS = 32
MAX_SECONDS = 20
# Configuration blocks are read independently of the optional module discovery.
# The identity/atomic rated-power span includes both words 20 and 21.
CONFIG_SPANS = ((10,1),(19,4),(36,1),(61,4),
    *tuple((a,min(8,192-a)) for a in range(98,192,8)),
    (210,8),(218,6),(231,7),(340,2))
# Read battery registers 587–594 in one FC03 response for coherent offline
# voltage/current/SOC validation; retain the narrower fallback reads.
# The already commissioned 552–558 status/relay group must not starve
# behind identity/configuration rotation during short transport recovery windows.
# This changes only supplemental order; paired capture layouts are unchanged.
# Previously successful FC03 ranges: clock 62–64 and report word 551.
# Use existing bounded supplemental opportunities; no change to paired reads.
FRESHNESS_SPANS = ((61,4),(545,8))
FRESHNESS_REFRESH_SECONDS = 30
FRESHNESS_RETRY_SECONDS = 60
# Give due freshness reads an opportunity before the ordinary-sweep
# interleave at attempt seven, retaining relay status as the first priority.
FAST = ((552,7),)+FRESHNESS_SPANS+((0,8),(11,8),(19,4),(604,105),(650,10),(587,8))
SLOW = tuple(g for g in PRIORITY if g not in FAST and g!=(19,2))
EXTENDED_RETRY_SECONDS = 3600
# Background budget per device per scheduling cycle. The ordinary catalog
# sweep is discovery/evidence only: no application page needs a catalog
# register younger than its own freshness budget except the configuration
# and identity groups scheduled explicitly below.
MAIN_SWEEP_QUOTA = 2
# Configuration groups (TOU, battery and grid settings) are consumed with a
# 600 s freshness limit. CONFIG_PER_CYCLE groups per cycle keeps a full pass
# near four cycles instead of ten.
CONFIG_PER_CYCLE = 4
# Identity words change only on firmware replacement; the diagnostics panel
# shows them as fresh for 300 s. BMS limits/alarms and battery capacity are
# consumed with a 600 s limit.
IDENTITY_GROUPS = ((0,8),(11,8),(19,4))
IDENTITY_REFRESH_SECONDS = 180
SLOW_REFRESH_GROUPS = ((102,1),(218,2),(220,2))
SLOW_REFRESH_SECONDS = 300
EXTENDED_PROBE_INTERVAL = 60
EXTENDED_FAILURE_LIMIT = 3
EXTENDED_BACKOFF_SECONDS = 900
_STATES = {}


def priority_delay(group, status, quality):
    if group in FRESHNESS_SPANS:
        return FRESHNESS_REFRESH_SECONDS if status=="ok" and quality=="good" else FRESHNESS_RETRY_SECONDS
    if status!="ok":
        return 60
    if group in IDENTITY_GROUPS:
        return IDENTITY_REFRESH_SECONDS
    if group in SLOW_REFRESH_GROUPS:
        return SLOW_REFRESH_SECONDS
    return 0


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
        base = supplemental_plan()
        core = [(g["start_address"],g["register_count"]) for g in plan_candidate_reads()["requests"]
                if g["function_code"]==3]
        # Only add atomic spans not already contained in a base/core request.
        extra=[(a,n) for a,n in ATOMIC_SPANS
               if not any(lo<=a and a+n<=lo+count for lo,count in base+core)]
        self.queue = deque((a,n,0.0) for a,n in base+extra)
        self.priority_after = {group:0.0 for group in set(PRIORITY+POWER_PRIORITY+FAST+CONFIG_SPANS)}
        self.config_queue = deque(CONFIG_SPANS)
        self.slow_queue = deque(SLOW)
        self.extended_after = 0.0
        self.extended_failures = 0
        self.observed = set()
        self.attempted = set()
        # Historical attempts are scheduling hints, never verified samples.
        self.extended_history_ready = False
        self.extended_seen = set()
        self.extended_last = {}

    def remember_extended(self, start, count, when):
        if start >= 10000:
            self.extended_seen.update(range(start, start + count))
            key = (start, count)
            self.extended_last[key] = max(when, self.extended_last.get(key, float('-inf')))

    def seed_extended(self, rows, now):
        catalog = catalog_addresses()
        for row in rows:
            a, n = int(row['start_address']), int(row['requested_count'])
            age = float(row['age_seconds'])
            if (a >= 10000 and 1 <= n <= 8 and 0 <= age <= 7*86400
                    and all(x in catalog for x in range(a, a+n))):
                self.remember_extended(a, n, now-age)
        self.extended_history_ready = True

    def next(self, now, *, extended=None):
        if extended is True:
            # Do not rotate the ordinary queue while selecting an optional
            # group. Prefer uncovered addresses, then untried exact layouts,
            # then the oldest attempt. Every group remains eligible for retry.
            eligible = [(i,a,n) for i,(a,n,after) in enumerate(self.queue)
                        if a >= 10000 and after <= now]
            if not eligible:
                return None
            def rank(item):
                i,a,n = item
                unseen = sum(x not in self.extended_seen for x in range(a,a+n))
                return (-unseen, self.extended_last.get((a,n), float('-inf')), i)
            i,a,n = min(eligible, key=rank)
            del self.queue[i]
            return a,n
        for _ in range(len(self.queue)):
            a, n, after = self.queue.popleft()
            is_extended=a>=10000
            if after <= now and (extended is None or is_extended==extended):
                return a, n
            self.queue.append((a, n, after))
        return None

    def priority_cycle(self, now):
        # Start with identity and real active power; rotate other priorities.
        # Take at most CONFIG_PER_CYCLE settings groups before the remaining telemetry.
        fast=[g for g in FAST if self.priority_after[g]<=now]
        def rotate(queue, count):
            result=[]
            for _ in range(len(queue)):
                if len(result)>=count:break
                g=queue.popleft();queue.append(g)
                if self.priority_after[g]<=now and g not in fast:
                    result.append(g)
            return result
        config=rotate(self.config_queue,CONFIG_PER_CYCLE)
        slow=rotate(self.slow_queue,len(self.slow_queue))
        self.slow_queue.rotate(-1)
        # Interleave config groups with remaining telemetry. Retain
        # the queue rotation across cycles even if budget runs out.
        return deque(dict.fromkeys(fast+config+slow))

    def extended_result(self, successful, now):
        """Throttle only the optional address class; never declare it absent."""
        self.extended_failures = 0 if successful else self.extended_failures + 1
        delay = (EXTENDED_BACKOFF_SECONDS if self.extended_failures >= EXTENDED_FAILURE_LIMIT
                 else EXTENDED_PROBE_INTERVAL)
        self.extended_after = now + delay

    def result(self, start, count, status, code, now):
        self.attempted.update(range(start, start + count))
        self.remember_extended(start, count, now)
        if status == "ok":
            self.observed.update(range(start, start + count))
            self.queue.append((start, count, now))
        elif start>=10000:
            # The physical audit found timeouts throughout optional BMS ranges.
            # Do not explode every timeout into many failing singleton probes.
            # Retain the group for bounded retry; this is not an absent verdict.
            self.queue.append((start,count,now+EXTENDED_RETRY_SECONDS))
        elif count > 1 and (status == "timeout" or (status == "exception" and code == 2)):
            half = count // 2
            self.queue.append((start, half, now))
            self.queue.append((start + half, count - half, now))
        else:
            self.queue.append((start, count, now + RETRY_SECONDS))


def seed_extended_history(db, device, state):
    """Bounded historical hint; no new writes, no unsupported-register verdict."""
    with db.cursor() as cur:
        cur.execute(
            "SELECT /*+ MAX_EXECUTION_TIME(1500) */ start_address,requested_count,"
            "TIMESTAMPDIFF(MICROSECOND,last_attempt_utc,UTC_TIMESTAMP(6))/1000000.0 AS age_seconds "
            "FROM rakurs_extended_scan_history_v1 WHERE device_id=%s LIMIT 513", (device['id'],))
        rows = cur.fetchall()
    if len(rows)>512:
        LOG.warning('Extended history exceeds bounded span inventory device=%s',device['device_key'])
        return False
    state.seed_extended(rows,monotonic())
    return True


# The four exact requests already archived by a complete paired batch.
# Never suppress identity, narrower fallback spans or ordinary discovery.
PAIRED_PRIORITY_SPANS = frozenset(((587,8),(210,8),(604,105),(650,10)))


def credited_priorities(device, credit, now):
    if credit is None or os.getenv("RAKURS_PAIRED_SNAPSHOT_APPROVED")!="YES":
        return frozenset()
    ident, expires=credit
    if ident!=identity(device) or now>=expires:
        return frozenset()
    return PAIRED_PRIORITY_SPANS


def counter_credit_valid(device, credit, now):
    if (credit is None or os.getenv("RAKURS_PAIRED_COUNTERS_APPROVED")!="YES"
            or os.getenv("RAKURS_WIDE_PAIRED_APPROVED")!="YES"
            or os.getenv("RAKURS_PAIRED_SNAPSHOT_APPROVED")!="YES"
            or not counter_snapshot_approved(device) or persistent_rtu.quarantined(device["transport"])):
        return False
    ident,expires=credit
    return ident==identity(device) and now<expires


def coverage_until(device, fc, address, count, power_credit, counter_credit, now):
    """A request is redundant only inside ONE fully archived physical span.
    Never join adjacent spans or treat deferred discovery as a real sample.
    """
    if (os.getenv("RAKURS_COVERAGE_DEDUP_APPROVED")!="YES" or fc!=3
            or not 1<=count<=125 or device["transport"]!="rtu_tcp"
            or not persistent_rtu.enabled or persistent_rtu.quarantined(device["transport"])
            or any(os.getenv(key)!="YES" for key in (
                "RAKURS_POLL_COMMISSIONED","RAKURS_RAW_GROUP_CAPTURE_APPROVED",
                "RAKURS_FULL_REGISTER_SCAN_APPROVED","RAKURS_PAIRED_SNAPSHOT_APPROVED",
                "RAKURS_WIDE_PAIRED_APPROVED"))):
        return None
    if power_credit is not None:
        ident,expires=power_credit
        if ident==identity(device) and now<expires:
            if any(lo<=address and address+count<=lo+n for lo,n in ((584,125),(210,8))):
                return expires
    if counter_credit_valid(device,counter_credit,now):
        lo,n=COUNTER_SNAPSHOT_SPAN
        if lo<=address and address+count<=lo+n:
            return counter_credit[1]
    return None


def capture_supplemental(db, device, *, deadline, permit, heartbeat=None, paired_credit=None, checkpoint=None, counter_wide=False, counter_credit=None,power_credit=None):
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
    urgent=state.priority_cycle(monotonic())
    optimized=(power_credit is not None and checkpoint is not None
               and os.getenv("RAKURS_COVERAGE_DEDUP_APPROVED")=="YES")
    covered=frozenset() if optimized else credited_priorities(device, paired_credit, monotonic())
    skipped=sum(g in covered for g in urgent)
    urgent=deque(g for g in urgent if g not in covered)
    counter_saved=False
    counter_skipped=0
    paired_counter_skipped=0
    coverage_priority_skipped=0
    coverage_ordinary_skipped=0
    # Preserve legacy priorities until this exact wide reply is archived.
    # Only scheduled invocations opt in; a failed wide read cools down for
    # five minutes so the existing narrow fallback keeps a chance to run.
    if (counter_wide and counter_snapshot_approved(device)
            and state.priority_after.get(COUNTER_SNAPSHOT_SPAN,0)<=monotonic()):
        position=0
        for g in urgent:
            if g not in FAST:
                break
            position+=1
        urgent.insert(position,COUNTER_SNAPSHOT_SPAN)
    ordinary_attempted=0
    extended_attempted=0
    allow_extended=not persistent_rtu.extended_deferred(device['transport'])
    while attempted < MAX_REQUESTS and consecutive < 3:
        # Yield only between transactions, before fresh admission and before
        # removing a group from the rotating queue. Keep the original budget.
        if checkpoint is not None:
            checkpoint()
        if persistent_rtu.quarantined(device['transport']):
            break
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
        # Seed only when an optional probe is eligible and ordinary work has
        # already received its quota. SQL transport errors must propagate.
        if (allow_extended and ordinary_attempted>=MAIN_SWEEP_QUOTA and extended_attempted==0
                and state.extended_after<=monotonic()
                and not state.extended_history_ready
                and os.getenv('RAKURS_EXTENDED_HISTORY_FAIRNESS')=='YES'):
            try:
                if not seed_extended_history(db, fresh, state):
                    state.extended_after=monotonic()+EXTENDED_BACKOFF_SECONDS
            except pymysql.MySQLError as exc:
                if not exc.args or exc.args[0] not in (1142,1146,1356,3024):
                    raise
                LOG.warning('Extended history unavailable device=%s code=%s',fresh['device_key'],exc.args[0])
                state.extended_after=monotonic()+EXTENDED_BACKOFF_SECONDS
            # Recheck admission and budget after the extra SQL round trip.
            if not permit():
                break
            fresh=next((d for d in ready_devices(db) if d['id']==device['id']),None)
            if fresh is None or identity(fresh)!=ident:
                break
            if any(os.getenv(key)!='YES' for key in (
                    'RAKURS_POLL_COMMISSIONED','RAKURS_RAW_GROUP_CAPTURE_APPROVED',
                    'RAKURS_FULL_REGISTER_SCAN_APPROVED')):
                break
            if monotonic()+int(fresh['timeout_ms'])/1000>limit:
                break
        # After critical/config requests, interleave four main-sweep
        # opportunities with remaining priorities. The deadline and request
        # cap are unchanged. Optional BMS probes cannot preempt this quota.
        priority=bool(urgent)
        group=None
        if attempted>=7 and ordinary_attempted<MAIN_SWEEP_QUOTA and (attempted-7)%2==0:
            group=state.next(monotonic(),extended=False)
            if group is not None:priority=False
        if (allow_extended and group is None and attempted>=14 and ordinary_attempted>=MAIN_SWEEP_QUOTA
                and extended_attempted==0 and state.extended_after<=monotonic()):
            group=state.next(monotonic(),extended=True)
            if group is not None:priority=False
        if group is None and urgent:
            group=urgent.popleft();priority=True
        if group is None:
            priority=False
            if ordinary_attempted<MAIN_SWEEP_QUOTA:
                group=state.next(monotonic(),extended=False)
            if allow_extended and group is None and extended_attempted==0 and state.extended_after<=monotonic():
                group=state.next(monotonic(),extended=True)
            # No fill-in: once priorities and the sweep quota are spent the
            # cycle ends instead of reading the catalog until MAX_REQUESTS.
        if group is None:break
        if not priority:
            if group[0]>=10000:extended_attempted+=1
            else:ordinary_attempted+=1
        address, count = group
        if optimized:
            expiry=coverage_until(fresh,3,address,count,power_credit(),
                                  counter_credit() if counter_credit else None,monotonic())
            if expiry is not None:
                if priority:
                    coverage_priority_skipped+=1
                else:
                    # Preserve the original group and retry eligibility. No
                    # synthetic observation or successful attempt is recorded.
                    state.queue.append((address,count,expiry))
                    ordinary_attempted-=1
                    coverage_ordinary_skipped+=1
                continue
        # Only skip a fully contained priority request when a fresh, complete
        # paired counter capture exists. Ordinary discovery and manual scans
        # retain their own coverage. Recheck credit after each checkpoint.
        if priority and counter_credit is not None:
            lo,n=COUNTER_SNAPSHOT_SPAN
            if (lo<=address and address+count<=lo+n
                    and counter_credit_valid(fresh,counter_credit(),monotonic())):
                paired_counter_skipped+=1
                continue
        attempted += 1
        try:
            if heartbeat is not None:
                heartbeat()
            if monotonic() + int(fresh["timeout_ms"]) / 1000 > limit:
                if not priority:
                    state.queue.appendleft((address, count, 0.0))
                break
            is_counter=priority and group==COUNTER_SNAPSHOT_SPAN
            if is_counter and not (counter_wide and counter_snapshot_approved(fresh)):
                attempted -= 1
                continue
            options={"counter_snapshot":True} if is_counter else {}
            payload = poll_probe(dict(fresh, function_code=3,
                register_address=address, register_count=count,
                power_snapshot=priority and group in POWER_SNAPSHOT_SPANS,**options))
            frame = payload["frames"][0]
            if (payload["device_key"] != fresh["device_key"] or
                    payload["slave_id"] != int(fresh["slave_id"]) or
                    len(payload["frames"]) != 1 or payload["fields"] or payload["signals"] or
                    frame["function_code"] != 3 or frame["start_address"] != address or
                    frame["requested_count"] != count):
                raise ValueError("Unexpected supplemental frame identity")
            # Keep real failure frames as diagnostics; never synthesize samples.
            payload = dict(payload, ingest_source=SOURCE)
            if capture_outbox.active is not None:
                receipt=capture_outbox.active.archive(db,payload,fresh,persist,
                    events=os.getenv("RAKURS_RAW_REGISTER_EVENTS_APPROVED")=="YES")
            elif os.getenv("RAKURS_RAW_REGISTER_EVENTS_APPROVED")=="YES":
                from .raw_register_events import persist_changes
                db.begin()
                try:
                    receipt=persist(db,payload,manage_transaction=False)
                    if receipt["status"]!="saved":
                        raise ValueError("Supplemental capture not saved")
                    persist_changes(db,fresh["id"],normalize(payload),receipt["poll_id"])
                    db.commit()
                except Exception:
                    db.rollback()
                    raise
            else:
                receipt = persist(db, payload)
            if receipt["status"] != "saved":
                raise ValueError("Supplemental capture not saved")
            status = frame["status"]
            if priority:
                state.attempted.update(range(address,address+count))
                if status=="ok":
                    state.observed.update(range(address,address+count))
                # A failed priority group remains in the ordinary sweep and is
                # retried as a priority after a bounded cooldown.
                # Configuration and slow telemetry are scheduled by rotation,
                # not a fixed head of the queue; fast readings recur each cycle.
                if is_counter:
                    counter_saved=status=="ok" and payload["quality"]=="good"
                    state.priority_after[group]=monotonic()+(0 if counter_saved else 300)
                    if counter_saved:
                        lo,n=COUNTER_SNAPSHOT_SPAN
                        retained=deque(g for g in urgent if not (lo<=g[0] and g[0]+g[1]<=lo+n))
                        counter_skipped+=len(urgent)-len(retained)
                        urgent=retained
                else:
                    state.priority_after[group]=monotonic()+priority_delay(group,status,payload["quality"])
            else:
                state.result(address, count, status, frame.get("exception_code"), monotonic())
            if address>=10000:
                state.extended_result(status=="ok" and payload["quality"]=="good",monotonic())
            if status == "ok" and payload["quality"] == "good":
                saved += 1
                consecutive = 0
            else:
                failures += 1
                consecutive += 1
        except persistent_rtu.ProbeDeferred:
            attempted -= 1
            if not priority:
                state.queue.appendleft((address,count,0.0))
                if address>=10000:
                    extended_attempted -= 1
                else:
                    ordinary_attempted -= 1
            break
        except (OSError, ValueError, RuntimeError) as exc:
            # Do not treat an invalid wire reply as an unsupported address.
            if priority:
                state.priority_after[group]=monotonic()+(300 if group==COUNTER_SNAPSHOT_SPAN else 60)
            else:
                state.queue.append((address, count, monotonic() + RETRY_SECONDS))
            if address>=10000:
                state.remember_extended(address,count,monotonic())
                state.extended_result(False,monotonic())
            failures += 1
            consecutive += 1
            LOG.warning("Supplemental read rejected device=%s address=%d count=%d error=%s",
                        device["device_key"], address, count, type(exc).__name__)
    report = {"attempted_groups": attempted, "saved_groups": saved,
              "failed_groups": failures, "ordinary_groups": ordinary_attempted, "extended_groups": extended_attempted,
              "paired_priority_skipped": skipped,
              "wide_counter_saved":counter_saved,
              "counter_priority_skipped":counter_skipped,
              "paired_counter_priority_skipped":paired_counter_skipped,
              "coverage_priority_skipped":coverage_priority_skipped,
              "coverage_ordinary_skipped":coverage_ordinary_skipped,
              "extended_discovery_deferred": not allow_extended,
              "extended_history_ready": state.extended_history_ready,
              "extended_scheduling_seen_addresses": len(state.extended_seen),
              "extended_consecutive_failures": state.extended_failures,
              "extended_retry_after_seconds": max(0,round(state.extended_after-monotonic())),
              "observed_addresses": len(state.observed),
              "attempted_addresses": len(state.attempted),
              "planned_addresses": sum(n for _, n in supplemental_plan())}
    LOG.info("Supplemental register coverage device=%s %s", device["device_key"], report)
    return report
