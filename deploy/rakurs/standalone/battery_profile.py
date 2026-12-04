"""Photo-observed inventory, not BMS telemetry or an operating limit."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

from .pv_profile import _load, _publish

CONFIG = Path("/etc/rakurs/battery-profile.json")
MODEL = "SE-G5.1 Pro-B"
SOURCE = "https://deyeess.com/product/se-g5-1-pro-b/"

def validate(raw):
    if not isinstance(raw, dict) or set(raw) != {"version", "model", "module_count", "observed_on"}:
        raise ValueError("Invalid battery profile schema")
    if type(raw["version"]) is not int or raw["version"] != 1 or raw["model"] != MODEL:
        raise ValueError("Unknown battery profile model or version")
    count = raw["module_count"]
    if type(count) is not int or not 1 <= count <= 64:
        raise ValueError("Invalid observed module count")
    observed = raw["observed_on"]
    if not isinstance(observed, str) or date.fromisoformat(observed).isoformat() != observed:
        raise ValueError("Invalid observation date")
    return dict(raw)

def load(path=None):
    return _load(path or CONFIG, validate)

def publish(value, path=None):
    return _publish(value, path or CONFIG, validate, load)

def describe(profile):
    profile = validate(profile)
    count = profile["module_count"]
    return {**profile, "manufacturer": "Deye", "chemistry": "LiFePO4",
            "nominal_voltage_v": 51.2, "module_ah": 100,
            "module_nominal_kwh": 5.12, "nominal_kwh": round(count * 5.12, 2),
            "nominal_ah_if_parallel": count * 100,
            "recommended_dod_pct": 90,
            "nominal_window_kwh_at_recommended_dod": round(count * 5.12 * .9, 3),
            "manufacturer_source": SOURCE,
            "inventory_source": "owner_photographs",
            "physical_topology_verified": False,
            "actual_capacity_verified": False,
            "bms_mapping_verified": False,
            "operating_current_limits_verified": False}

def public_profile():
    try:
        profile = load()
        return {"state": "configured", "profile": describe(profile)} if profile else {"state": "not_configured"}
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return {"state": "configuration_error"}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    for name in ("check", "apply", "show"):
        mode.add_argument("--" + name, action="store_true")
    args = parser.parse_args()
    if args.show:
        result = public_profile()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["state"] == "configuration_error":
            raise SystemExit(1)
        return
    try:
        raw = sys.stdin.read(8193)
        if len(raw) > 8192:
            raise ValueError("Input too large")
        value = validate(json.loads(raw))
        if args.apply:
            print("BATTERY_PROFILE=" + ("UPDATED" if publish(value) else "UNCHANGED"))
        else:
            print("BATTERY_PROFILE_CHECK=PASS")
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        raise SystemExit("BATTERY_PROFILE=REJECTED") from None
    print("MYSQL_WRITES=0 MODBUS_COMMANDS=0")

if __name__ == "__main__":
    main()
