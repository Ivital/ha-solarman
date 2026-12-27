"""Integrated telemetry: grid metadata provenance and partial daily PV reports."""
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import app as a

class TelemetryIntegrated(unittest.TestCase):
    def test_grid_bit_current_exact_register(self):
        row={"field_key":"p3_0149","value_decimal":Decimal(0),"value_text":None,
             "quality":"good","observed_at_utc":datetime(2026,12,14,10),
             "ingest_source":"rakurs_verified_decoder","transport_unit_id":1,
             "field_unit":None,"binding_signal_id":None,"evidence_signal_id":None,
             "binding_fc":3,"binding_start":552,"binding_count":1,"binding_offsets":None,"age_us":120000000}
        for changes,expected in [({},True),({"age_us":120000001},False),({"binding_start":553},False),
                                 ({"value_decimal":Decimal(2)},False),({"value_text":"1"},False),({"age_us":-1},False)]:
            with self.subTest(changes=changes),patch.object(a,"rows",side_effect=[[{"id":7,"field_key":"p3_0149"}],[dict(row,**changes)]]) as read:
                result=a.physical_metadata_reports(1,["grid_status"])
                self.assertEqual("grid_status" in result,expected)
                sql=read.call_args_list[1].args[0]
                self.assertNotIn("AND x.quality='good'",sql)
                if expected:
                    self.assertEqual(result["grid_status"]["raw_value"],"Біт: 0")
                    self.assertFalse(result["grid_status"]["physical_state_verified"])

    def test_daily_detail_keeps_zero_future_and_missing_distinct(self):
        start=datetime(2026,12,11,22)
        end=datetime(2026,12,15,10)
        now=datetime(2026,12,14,10)
        base=lambda day:{"before_midnight":json.dumps({"value":"500.0","observed_at":day+" 21:59:50"}),
                         "after_midnight":json.dumps({"value":"500.0","observed_at":day+" 22:00:20"})}
        data=[
            {"day":"2026-12-12","reading":json.dumps({"value":"500.000000","observed_at":"2026-12-12 21:59:59.123456"}),**base("2026-12-11")},
            {"day":"2026-12-13","reading":None},
            {"day":"2026-12-14","reading":json.dumps({"value":"504.123456789","observed_at":"2026-12-14 09:59:59.123456"}),**base("2026-12-13")},
            {"day":"2026-12-15","reading":None}
        ]
        with patch.object(a,"rows",return_value=data) as read:
            result=a.daily_pv_readings(1,start,end,details=True,now=now)
        self.assertEqual([r["state"] for r in result],["elapsed","missing","ongoing","future"])
        self.assertEqual([r["value"] for r in result],[Decimal(0),None,Decimal("4.123456789"),None])
        self.assertTrue(all(r["coverage_verified"] is False for r in result))
        self.assertEqual(read.call_args.args[1][-7],now)
        self.assertEqual(result[2]["observed_at_utc"].microsecond,123456)
        self.assertIn("JSON_OBJECT",read.call_args.args[0])

    def test_partial_selected_day_does_not_claim_full_coverage(self):
        start=datetime(2026,12,12,10)
        end=datetime(2026,12,12,11)
        with patch.object(a,"rows",return_value=[{"day":"2026-12-12","reading":json.dumps({"value":"11.5","observed_at":"2026-12-12 10:59:59"}),
                                                  "before_midnight":json.dumps({"value":"10","observed_at":"2026-12-11 21:00:00"}),
                                                  "after_midnight":json.dumps({"value":"10","observed_at":"2026-12-11 23:00:00"})}]):
            report=a.daily_pv_readings(1,start,end,details=True,now=datetime(2026,12,14))[0]
        self.assertEqual(report["state"],"partial")
        self.assertFalse(report["coverage_verified"])
        self.assertEqual(report["value"],Decimal("1.5"))

if __name__=="__main__":unittest.main()
