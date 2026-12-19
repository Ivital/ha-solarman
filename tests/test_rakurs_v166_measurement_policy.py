"""Latest PF is not last-accepted metadata; no numeric SOH fallback."""
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import app as m, core_blueprint as core_routes


class MeasurementPolicyTests(unittest.TestCase):
    def pf(self,**changes):
        return dict(field_key="p3_0180",field_unit="%",binding_fc=3,binding_start=621,
            binding_count=1,binding_offsets=None,age_us=7000000,quality="good",
            value_decimal=Decimal("97.5"),value_text=None,observed_at_utc=datetime(2026,12,14),
            ingest_source="rakurs_verified_decoder")|changes

    def read_pf(self,row):
        with patch.object(m,"rows",side_effect=[[dict(id=180,field_key="p3_0180")],[row]]) as query:
            result=m.physical_metadata_reports(1,["grid_power_factor"])
        sql,args=query.call_args.args
        self.assertEqual(args,(1,180,"p3_0180"))
        self.assertIn("WHERE x.device_id=%s AND x.field_id=%s ORDER BY x.observed_at_utc DESC LIMIT 1",sql)
        self.assertNotIn("x.quality='good'",sql)
        self.assertIn("m.quality='good'",sql)
        self.assertIn("e.mapping_revision=b.mapping_revision",sql)
        return result

    def test_valid_local_pf_not_system(self):
        r=self.read_pf(self.pf())["grid_power_factor"]
        self.assertEqual(r["value_decimal"],Decimal("97.5"))
        self.assertFalse(r["physical_pf_verified"])
        self.assertFalse(r["aggregation_verified"])
        self.assertTrue(r["report_only"])
        self.assertEqual(self.read_pf(self.pf(value_decimal=Decimal(0)))["grid_power_factor"]["value_decimal"],Decimal(0))
        self.assertEqual(self.read_pf(self.pf(value_decimal=Decimal("-39.1")))["grid_power_factor"]["value_decimal"],Decimal("-39.1"))

    def test_reject_latest_invalid_or_old_pf(self):
        for changes in (dict(value_decimal=None,value_text="FFFF"),dict(value_decimal=Decimal("100.01")),
            dict(value_decimal=Decimal("-100.01")),dict(value_decimal=Decimal("NaN")),dict(field_unit="V"),
            dict(binding_start=620),dict(binding_fc=4),dict(binding_offsets=[1]),
            dict(age_us=-1),dict(age_us=120000001)):
            with self.subTest(changes=changes):
                self.assertEqual(self.read_pf(self.pf(**changes)),{})

    def test_no_legacy_pf_and_no_unverified_soh(self):
        with m.app.test_request_context("/api/v1/latest?keys=grid_power_factor"),patch.object(m,"selected_overview_device_id",return_value=1),patch.object(m,"current_selected_signal_rows") as read,patch.object(m,"physical_metadata_reports",return_value={}):
            self.assertEqual(core_routes.latest().get_json()["values"],{})
            read.assert_not_called()
        base=dict(signal_key="battery_soh",value_decimal=Decimal(98),unit="%",quality="good",
                  ingest_source="rakurs_verified_decoder",register_verified=True)
        for changes in (dict(ingest_source="legacy"),dict(register_verified=False),dict(unit="V"),
                        dict(value_decimal=0),dict(value_decimal=101),dict(value_decimal=None)):
            with m.app.test_request_context("/api/v1/latest?keys=battery_soh"),patch.object(m,"selected_overview_device_id",return_value=1),patch.object(m,"current_selected_signal_rows",return_value=[base|changes]),patch.object(m,"physical_metadata_reports",return_value={}):
                self.assertEqual(core_routes.latest().get_json()["values"],{})
        with m.app.test_request_context("/api/v1/latest?keys=battery_soh"),patch.object(m,"selected_overview_device_id",return_value=1),patch.object(m,"current_selected_signal_rows",return_value=[base]),patch.object(m,"physical_metadata_reports",return_value={}):
            soh=core_routes.latest().get_json()["values"]["battery_soh"]
            self.assertFalse(soh["system_soh_verified"])
            self.assertFalse(soh["capacity_weighted_soh_verified"])


if __name__=="__main__":
    unittest.main()
