#!/usr/bin/env python3
"""V166 #303–304: read-only exact current binding evidence for grid settings."""
import json
from decimal import Decimal, InvalidOperation
from standalone import app as m
from standalone.archive_integrity import selected_words

# Names and scaling in the repository's commissioned reference profile.
# Matching a binding is archive evidence, not physical certification.
FIELDS={
    "p3_0055":(138,None,None),
    "p3_0101":(180,"s",Decimal("65534")),
    "p3_0102":(183,None,None),
    "p3_0103":(185,"V",Decimal("400")),
    "p3_0104":(186,"V",Decimal("400")),
    "p3_0105":(187,"Hz",Decimal("70")),
    "p3_0106":(188,"Hz",Decimal("70")),
}
BUDGET=600


def emit(key,value):
    print(key,json.dumps(value,default=str,ensure_ascii=False),flush=True)


def classify(row,addr,unit,maximum,cutoff):
    if row is None:
        return "missing",None,None
    stamp=row.get("observed_at_utc")
    age=(cutoff-stamp).total_seconds() if stamp is not None else None
    if not row.get("binding_active") or not row.get("physical_verified"):
        return "unverified",None,age
    if row.get("binding_fc")!=3 or selected_words(row)!=[addr] or row.get("unit")!=unit:
        return "binding_mismatch",None,age
    if age is None or age<0:
        return "invalid_timestamp",None,age
    if unit is None:
        val=row.get("value_text")
        if not isinstance(val,str) or not val or row.get("value_decimal") is not None:
            return "invalid_raw",None,age
    else:
        try:
            val=Decimal(str(row.get("value_decimal")))
            if (row.get("value_text") is not None or not val.is_finite() or not 0<=val<=maximum
                    or (unit=="s" and val!=val.to_integral_value())):
                return "invalid_numeric",None,age
        except (InvalidOperation,ValueError,TypeError):
            return "invalid_numeric",None,age
    return ("fresh" if age<=BUDGET else "archived"),val,age


def main():
    with m.app.app_context():
        db=m.conn()
        try:
            with db.cursor() as c:
                c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                c.execute("SELECT UTC_TIMESTAMP(6) AS now_utc")
                cutoff=c.fetchone()["now_utc"]
                slots={}
                for d in m.parallel_registered_devices():
                    slot=d["slot_no"]
                    if (slot not in (1,2) or d["device_key"]!=f"deye_inverter_{slot}" or
                        d["kind"]!="inverter" or d["model"]!="SUN-20K-SG05LP3-EU-SM2" or
                        d["member_verified"]!=1 or d["transport_verified"]!=1):
                        continue
                    if slot in slots:
                        raise ValueError("Duplicate physical slot")
                    rows=m.latest_modbus_fields(d["id"])
                    index={}
                    for r in rows:
                        if r["field_key"] in FIELDS:
                            if r["field_key"] in index:
                                raise ValueError("Duplicate field")
                            index[r["field_key"]]=r
                    result={}
                    for key,(addr,unit,maximum) in FIELDS.items():
                        r=index.get(key)
                        state,val,age=classify(r,addr,unit,maximum,cutoff)
                        item=dict(slot=slot,device_id=d["id"],key=key,address=addr,unit=unit,
                            state=state,value=val,age_seconds=age,age_limit_seconds=BUDGET,
                            observed_at_utc=r.get("observed_at_utc") if r else None,
                            poll_id=r.get("evidence_poll_id") if r else None,
                            frame_id=r.get("evidence_frame_id") if r else None,
                            revision=r.get("evidence_mapping_revision") if r else None,
                            label=r.get("field_name") if r else None,
                            raw_context=unit is None)
                        result[addr]=item
                        emit("GRID_SETTING",item)
                    slots[slot]=result
                for _,(addr,unit,_) in FIELDS.items():
                    a=slots.get(1,{}).get(addr,{})
                    b=slots.get(2,{}).get(addr,{})
                    fresh=a.get("state")==b.get("state")=="fresh"
                    emit("GRID_SETTING_PAIR",dict(address=addr,unit=unit,
                        state=("equal" if a["value"]==b["value"] else "different") if fresh else "unavailable",
                        capture_skew_seconds=abs((a["observed_at_utc"]-b["observed_at_utc"]).total_seconds()) if fresh else None,
                        simultaneous=fresh and a["observed_at_utc"]==b["observed_at_utc"]))
                for slot,fields in slots.items():
                    for lo,hi in ((186,185),(188,187)):
                        low,high=fields[lo],fields[hi]
                        valid=low["state"]==high["state"]=="fresh"
                        emit("GRID_SETTING_ORDER",dict(slot=slot,low_address=lo,high_address=hi,
                            state=("ordered" if low["value"]<high["value"] else "review") if valid else "unavailable",
                            same_frame=valid and low["frame_id"]==high["frame_id"] and low["observed_at_utc"]==high["observed_at_utc"]))
                emit("GRID_SETTINGS_SCOPE",dict(cutoff_utc=cutoff,slots=sorted(slots),
                    configured_voltage_basis_verified=False,firmware_semantics_verified=False,
                    physical_protection_verified=False,reconnection_observed=False,
                    no_control_commands=True,atomic_snapshot=False))
                if set(slots)!={1,2}:
                    raise ValueError("Physical pair incomplete")
        finally:
            db.rollback()
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("RAKURS_V166_GRID_SETTINGS_INVENTORY=COMPLETE")
    print("G7=OPEN")


if __name__=="__main__":
    main()
