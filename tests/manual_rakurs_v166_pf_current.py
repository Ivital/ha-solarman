"""Explain missing current PF without replaying accepted archived captures.

Read one current field per slot and observe the installed metadata SQL result.
No schema change, no I/O to inverters and no edits to the installed application.
"""
from decimal import Decimal
from time import monotonic
from unittest.mock import patch
import json
from standalone import app as m
from standalone.archive_integrity import selected_words

KEY="grid_power_factor"
FIELD="p3_0180"


def emit(tag, **data):
    print(tag,json.dumps(data,default=str,ensure_ascii=False),flush=True)


def describe(record):
    keys=("value_decimal","value_text","quality","ingest_source","observed_at_utc",
          "binding_active","physical_verified","binding_fc","binding_start","binding_count",
          "binding_offsets","unit","field_unit","age_seconds","age_us","evidence_frame_id",
          "evidence_poll_id","evidence_mapping_revision","binding_signal_id","evidence_signal_id")
    return {**{k:record[k] for k in keys if k in record},
            "selected_addresses":selected_words(dict(record,binding_active=record.get("binding_active",1))),
            "age_us_type":type(record.get("age_us")).__name__}


def reason(latest,matched,projected):
    if projected:
        return "projected"
    if not latest or latest.get("observed_at_utc") is None:
        return "missing_latest"
    if latest.get("quality")!="good":
        return "latest_quality_"+str(latest.get("quality"))
    if latest.get("ingest_source")!="rakurs_verified_decoder":
        return "latest_source"
    if not latest.get("binding_active"):
        return "binding_inactive"
    if not latest.get("physical_verified"):
        return "latest_evidence_rejected"
    if not matched:
        return "metadata_join_excluded"
    if len(matched)!=1:
        return "metadata_join_ambiguous"
    r=matched[0]
    if r.get("field_unit")!="%" or r.get("binding_fc")!=3 or selected_words(dict(r,binding_active=1))!=[621]:
        return "metadata_binding_mismatch"
    age=r.get("age_us")
    if type(age) is not int:
        return "metadata_age_type"
    if not 0<=age<=120000000:
        return "metadata_age_outside_budget"
    if r.get("value_decimal") is None or r.get("value_text") is not None:
        return "metadata_value_missing_or_text"
    try:
        value=Decimal(str(r["value_decimal"]))
        if not value.is_finite() or not -100<=value<=100:
            return "metadata_signed_range"
    except (ArithmeticError,ValueError,TypeError):
        return "metadata_invalid_decimal"
    return "unexpected_projection_exclusion"


def main():
    with m.app.app_context():
        db=m.conn()
        try:
            with db.cursor() as cur:
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            for slot in (1,2):
                started=monotonic()
                records=m.latest_modbus_fields(slot,field_key=FIELD)
                if len(records)!=1:
                    raise ValueError("Expected one PF catalog entry")
                latest=records[0]
                sql_rows=[]
                original=m.rows
                def capture(sql,params=()):
                    result=original(sql,params)
                    if "AS latest_metadata" in sql:
                        sql_rows.extend(result)
                    return result
                with patch.object(m,"rows",side_effect=capture):
                    projected=m.physical_metadata_reports(slot,[KEY]).get(KEY)
                emit("PF_CURRENT_FIELD",slot=slot,**describe(latest))
                emit("PF_METADATA_JOIN",slot=slot,count=len(sql_rows),rows=[describe(r) for r in sql_rows])
                emit("PF_CURRENT_RESULT",slot=slot,reason=reason(latest,sql_rows,projected),
                     projection=projected,elapsed_ms=round((monotonic()-started)*1000,2),
                     physical_pf_verified=False)
        finally:
            if db.open:
                db.rollback()
    print("MYSQL_WRITES=0")
    print("MODBUS_COMMANDS_SENT=0")
    print("PF_CURRENT_TRACE=COMPLETE G7=OPEN")


if __name__=="__main__":
    main()
