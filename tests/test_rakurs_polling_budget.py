"""Polling schedule contract: every consumed register stays inside its
freshness budget, and the catalog sweep cannot refill a cycle.

The budgets below are the limits enforced by the application when it labels
a value fresh (see app.device_diagnostic_fields, battery_planning and the
TOU/grid-protection evidence readers). If a consumer's limit changes, change
it here as well, so the schedule cannot silently starve it.
"""
import json
import math
import os
import sys
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy" / "rakurs"))
from standalone import app as web
from standalone import full_register_scan as scan
from standalone import paired_capture as paired

CATALOG = {f["key"]: f for f in json.loads(
    (ROOT / "deploy/rakurs/modbus_full_catalog.json").read_text(encoding="utf8"))["field_definitions"]}

CYCLE_SECONDS = 60          # rakurs_poll_settings.interval_seconds
RETRY_SECONDS = 60          # a failed priority group is retried next cycle
FAST_SPANS = ((584, 125), (210, 8), (708, 8))     # every ~10 s, paired lane
COUNTER_SPAN = (500, 43)                          # every ~30 s
STATUS_SPANS = tuple(scan.FRESHNESS_SPANS) + ((552, 7),)


def registers(spans):
    return {a for lo, n in spans for a in range(lo, lo + n)}


def key_registers(keys):
    result = set()
    for key in keys:
        result |= set(CATALOG[key]["registers"])
    return result


# Registers consumed with a 600 s freshness limit and not read by a fast lane.
SETTINGS_KEYS = (
    set(web.TOU_SETTINGS_KEYS)                         # TOU programs, battery and grid-charge settings
    | {f"p3_{n:04d}" for n in (21, 27, 28, 33, 34, 35, 161)}   # battery_setting_pairs
    | {f"p3_{n:04d}" for n in range(100, 107)}         # grid protection
    | {f"p3_{n:04d}" for n in (122, 123, 124, 125)}    # BMS alarm/fault/type codes
)
# Diagnostic fields with their own budget (identity 300 s, BMS codes 600 s,
# status 120 s). DEVICE_DIAGNOSTIC_FIELDS names the registers directly.
DIAGNOSTIC = {key: set(spec[0]) for key, spec in web.DEVICE_DIAGNOSTIC_FIELDS.items()}


class PollingBudgetTests(unittest.TestCase):
    def test_identity_constants_agree(self):
        self.assertEqual(scan.IDENTITY_GROUPS, paired.IDENTITY_SPANS)
        self.assertEqual(scan.IDENTITY_REFRESH_SECONDS, paired.IDENTITY_REFRESH_SECONDS)

    def test_every_settings_register_is_scheduled(self):
        wanted = key_registers(SETTINGS_KEYS)
        scheduled = (registers(FAST_SPANS) | registers([COUNTER_SPAN]) | registers(STATUS_SPANS)
                     | registers(scan.IDENTITY_GROUPS) | registers(scan.SLOW_REFRESH_GROUPS)
                     | registers(scan.CONFIG_SPANS))
        self.assertEqual(sorted(wanted - scheduled), [],
                         "consumed settings registers left to the discovery sweep")

    def test_every_diagnostic_register_is_scheduled(self):
        scheduled = (registers(FAST_SPANS) | registers([COUNTER_SPAN]) | registers(STATUS_SPANS)
                     | registers(scan.IDENTITY_GROUPS) | registers(scan.SLOW_REFRESH_GROUPS)
                     | registers(scan.CONFIG_SPANS))
        for key, regs in DIAGNOSTIC.items():
            self.assertTrue(regs <= scheduled, key)

    def test_configuration_pass_fits_the_600_second_limit(self):
        rotating = [g for g in scan.CONFIG_SPANS if g not in scan.FAST]
        cycles = math.ceil(len(rotating) / scan.CONFIG_PER_CYCLE)
        # A full pass, plus one cycle of scheduling slack, plus one retry.
        worst_age = (cycles + 1) * CYCLE_SECONDS + RETRY_SECONDS
        self.assertLessEqual(worst_age, 540, (cycles, worst_age))

    def test_identity_fits_the_300_second_limit(self):
        self.assertLessEqual(scan.IDENTITY_REFRESH_SECONDS + CYCLE_SECONDS, 300)
        for group in scan.IDENTITY_GROUPS:
            self.assertEqual(scan.priority_delay(group, "ok", "good"), scan.IDENTITY_REFRESH_SECONDS)
            self.assertEqual(scan.priority_delay(group, "timeout", "bad"), 60)

    def test_slow_refresh_groups_fit_the_600_second_limit(self):
        self.assertLessEqual(scan.SLOW_REFRESH_SECONDS + CYCLE_SECONDS + RETRY_SECONDS, 540)
        for group in scan.SLOW_REFRESH_GROUPS:
            self.assertIn(group, scan.PRIORITY)
            self.assertEqual(scan.priority_delay(group, "ok", "good"), scan.SLOW_REFRESH_SECONDS)
            self.assertEqual(scan.priority_delay(group, "timeout", "bad"), 60)

    def test_status_and_relay_groups_stay_inside_120_seconds(self):
        for group in STATUS_SPANS:
            self.assertIn(group, scan.FAST)
        for group in scan.FRESHNESS_SPANS:
            self.assertLessEqual(scan.priority_delay(group, "ok", "good") + CYCLE_SECONDS, 120)
        self.assertEqual(scan.priority_delay((552, 7), "ok", "good"), 0)

    def test_sweep_cannot_refill_the_cycle(self):
        device = dict(id=1, device_key="deye_inverter_1", gateway_ip="192.168.89.106",
                      gateway_port=50006, transport="rtu_tcp", slave_id=1, timeout_ms=2500)
        state = scan.Sweep()
        state.queue = deque((300 + 8 * i, 8, 0) for i in range(60))

        def probe(cfg):
            return dict(device_key=device["device_key"], slave_id=1, quality="good",
                        frames=[dict(status="ok", function_code=3,
                                     start_address=cfg["register_address"],
                                     requested_count=cfg["register_count"])],
                        fields=[], signals=[])
        env = {"RAKURS_FULL_REGISTER_SCAN_APPROVED": "YES", "RAKURS_POLL_COMMISSIONED": "YES",
               "RAKURS_RAW_GROUP_CAPTURE_APPROVED": "YES", "RAKURS_RAW_REGISTER_EVENTS_APPROVED": "NO"}
        with patch.dict(os.environ, env), \
             patch.object(scan, "_STATES", {scan.identity(device): state}), \
             patch.object(state, "priority_cycle", return_value=deque()), \
             patch.object(scan, "ready_devices", return_value=[device]), \
             patch.object(scan, "monotonic", return_value=100.0), \
             patch.object(scan, "poll_probe", side_effect=probe) as calls, \
             patch.object(scan, "persist", return_value={"status": "saved"}):
            report = scan.capture_supplemental(None, device, deadline=130, permit=lambda: True)
        self.assertEqual(calls.call_count, scan.MAIN_SWEEP_QUOTA)
        self.assertEqual(report["ordinary_groups"], scan.MAIN_SWEEP_QUOTA)

    def test_steady_state_request_budget(self):
        """Upper bound for the two-inverter site, from the schedule constants."""
        devices = 2
        fast = len(FAST_SPANS) * (60 / 10)                    # paired lane, every ~10 s
        counters = 60 / 30
        status = len(STATUS_SPANS) * 60 / CYCLE_SECONDS       # freshness lane, once per cycle
        identity = 2 * len(scan.IDENTITY_GROUPS) * 60 / scan.IDENTITY_REFRESH_SECONDS  # sweep + scheduler
        slow = len(scan.SLOW_REFRESH_GROUPS) * 60 / scan.SLOW_REFRESH_SECONDS
        config = scan.CONFIG_PER_CYCLE * 60 / CYCLE_SECONDS
        sweep = scan.MAIN_SWEEP_QUOTA * 60 / CYCLE_SECONDS
        per_minute = devices * (fast + counters + status + identity + slow + config + sweep)
        # The measured schedule before this change was about 97 requests/minute.
        self.assertLessEqual(per_minute, 66, per_minute)


if __name__ == "__main__":
    unittest.main()
