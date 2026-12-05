"""Candidate commissioning for the physically observed shared BMS source.

Requires a valid same-frame SOC and voltage. No dashboard signal, no
equipment I/O, no checkpoint reset. 0 and 0xffff are not yet interpreted.
Default review is read-only; apply requires explicit operator approval.
"""
from .commission_v88_bulk import main

PROFILE = [{
    "field_key": "p3_0119",
    "name": "Battery BMS Current",
    "addresses": [214, 215, 216],
    "unit": "A",
    "signal_key": None,
    "rule": {"mode": "deye_bms_current"},
    "bms": True,
}]

DEVICE_IDS = frozenset({1})

if __name__ == "__main__":
    main(profile=PROFILE, device_ids=DEVICE_IDS)
