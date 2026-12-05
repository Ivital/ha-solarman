"""Add only verified Deye wall-clock fields through the existing V88 gate.

No Modbus requests, clock setting, dashboard signal or timezone conversion.
Default review is read-only; --apply uses the existing explicit approval
and additive seeding/locking safeguards.
"""
from .commission_v88_bulk import main

PROFILE = [
    {
        "field_key": "p3_0015",
        "name": "Date & Time",
        "addresses": [62, 63, 64],
        "unit": None,
        "signal_key": None,
        "rule": {"mode": "deye_clock"},
        "bms": False,
    }
]

if __name__ == "__main__":
    main(profile=PROFILE)
