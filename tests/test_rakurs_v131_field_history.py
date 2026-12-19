"""V131 field-backed history, exact timestamps and no secondary CAN data."""
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import app as m, weather_pv_blueprint as weather_pv_routes

T=datetime(2026,12,8,17,32,42,751786)
D=dict(id=1,slot_no=1,device_key="deye_inverter_1",kind="inverter",
       member_verified=1,transport_verified=1)
P=dict(observed_at_utc=T,value_decimal=Decimal("0"),raw_value="[0]",quality="good",unit="год")

class FieldHistoryTests(unittest.TestCase):
    def test_compact_preserves_zero_and_microseconds(self):
        with m.app.test_request_context("/api/v1/history/range?format=compact-v1"):
            with patch.object(m,"one",return_value={"n":1}) as count, patch.object(m,"rows",return_value=[P]) as read:
                result=m.field_history_payload(D,"generator_day_hours",T,T+timedelta(minutes=15),auto=True)
        self.assertEqual(result["point_format"],"compact-v1")
        self.assertEqual(result["points"],[["2026-12-08T17:32:42.751786Z","0","[0]","good","год"]])
        self.assertEqual(result["history_source"],"verified_modbus_fields")
        self.assertFalse(result["aggregation_verified"])
        sql,params=read.call_args.args
        self.assertIn("e.mapping_revision=b.mapping_revision",sql)
        self.assertIn("f.captured_at_utc=e.observed_at_utc",sql)
        self.assertIn("rakurs_modbus_poll_fingerprints",sql)
        self.assertIn("b.signal_id IS NULL",sql)
        self.assertEqual(params,("год",1,"v1053_0539","h",T,T+timedelta(minutes=15),m.MAX_HISTORY))
        self.assertNotIn("NOT IN (0,-1)",count.call_args.args[0])

    def test_secondary_can_and_unverified_device_fail_closed(self):
        with m.app.test_request_context("/api/v1/history/range?format=compact-v1"):
            with patch.object(m,"rows") as read,patch.object(m,"one") as count:
                other=dict(D,id=2,slot_no=2,device_key="deye_inverter_2")
                r=m.field_history_payload(other,"bms_temperature",T,T,auto=True)
                self.assertEqual(r["state"],"not_applicable")
                self.assertEqual(r["points"],[])
                r=m.field_history_payload(dict(D,transport_verified=0),"generator_total_hours",T,T)
                self.assertEqual(r["state"],"unavailable")
                read.assert_not_called()
                count.assert_not_called()

    def test_current_report_rule_and_raw_pagination(self):
        with m.app.test_request_context("/api/v1/history/range"):
            with patch.object(m,"rows",return_value=[dict(P,value_decimal=Decimal(12),unit="А")]) as read:
                r=m.field_history_payload(D,"bms_current",T,T+timedelta(seconds=10),before=T+timedelta(seconds=9))
        sql,params=read.call_args.args
        self.assertIn("NOT IN (0,-1)",sql)
        self.assertIn("m.observed_at_utc<%s",sql)
        self.assertEqual(params[-2],T+timedelta(seconds=9))
        self.assertFalse(r["sign_verified"])
        self.assertEqual(r["source_slot"],1)

    def test_extrema_keep_actual_rows(self):
        with m.app.test_request_context("/api/v1/history/range?format=compact-v1"):
            with patch.object(m,"one",return_value={"n":1500}),patch.object(m,"rows",return_value=[dict(P,bucket_id=0)]) as read:
                r=m.field_history_payload(D,"generator_day_hours",T,T+timedelta(days=1),auto=True)
        self.assertEqual(r["sample_count"],1500)
        self.assertEqual(r["resolution"],"extrema")
        self.assertEqual(r["points"][0][-1],0)
        self.assertIn("ROW_NUMBER()",read.call_args.args[0])

    def test_range_route_does_not_use_legacy_table(self):
        with m.app.test_request_context("/api/v1/history/range",query_string=dict(
            key="bms_temperature",device=D["device_key"],start=T.isoformat()+"Z",
            end=(T+timedelta(minutes=15)).isoformat()+"Z",resolution="auto")):
            with patch.object(m,"parallel_registered_devices",return_value=[D]),patch.object(m,"one",return_value={"n":1}),patch.object(m,"rows",return_value=[dict(P,unit="°C",value_decimal=Decimal(22))]),patch.object(m,"chart_payload") as legacy:
                r=weather_pv_routes.history_range().get_json()
        self.assertEqual(r["points"][0]["value_decimal"],"22")
        self.assertEqual(r["field_key"],"v1053_0217")
        legacy.assert_not_called()

if __name__=="__main__":
    unittest.main()
