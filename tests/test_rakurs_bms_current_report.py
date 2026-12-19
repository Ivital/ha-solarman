from datetime import datetime
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import app as web, battery_blueprint as battery_routes, core_blueprint as core_routes


class BMSCurrentReportTests(unittest.TestCase):
    def row(self,**kw):
        return dict(field_key="p3_0119",field_unit="A",binding_signal_id=None,
                    evidence_signal_id=None,value_decimal=Decimal(51),value_text=None,
                    quality="good",ingest_source="rakurs_verified_decoder",
                    observed_at_utc=datetime(2026,12,6,16,17),**{}) | kw

    def test_projection_is_only_last_accepted_report(self):
        with patch.object(web,"rows",side_effect=[[dict(id=119,field_key="p3_0119")],[self.row()]]) as read:
            result=web.physical_metadata_reports(1,["bms_current"])["bms_current"]
        self.assertEqual(result["value_decimal"],Decimal(51))
        self.assertEqual(result["unit"],"А")
        self.assertEqual(result["source_field"],"p3_0119")
        self.assertTrue(result["last_accepted_report"])
        self.assertTrue(result["report_only"])
        self.assertFalse(result["sign_verified"])
        self.assertFalse(result["aggregation_verified"])
        sql,args=read.call_args.args
        self.assertEqual(read.call_count,2)
        self.assertEqual(read.call_args_list[0].args[1],("p3_0119",))
        self.assertEqual(args,(1,119,"p3_0119"))
        self.assertIn("WHERE x.device_id=%s AND x.field_id=%s",sql)
        self.assertIn("e.mapping_revision=b.mapping_revision",sql)
        self.assertIn("d.serial_number=b.serial_number",sql)
        self.assertIn("p.transport_verified=1",sql)

    def test_invalid_words_units_and_bindings_refused(self):
        for changes in [dict(value_decimal=v) for v in (None,0,-1,1001,-1001,Decimal("0.1"),Decimal("NaN"))]+[
                dict(field_unit="V"),dict(binding_signal_id=4),dict(evidence_signal_id=4)]:
            with self.subTest(changes=changes),patch.object(web,"rows",side_effect=[[dict(id=119,field_key="p3_0119")],[self.row(**changes)]]):
                self.assertEqual(web.physical_metadata_reports(1,["bms_current"]),{})

    def test_no_legacy_substitution_when_no_physical_report(self):
        with web.app.test_request_context("/api/v1/latest?keys=bms_current"):
            with patch.object(web,"selected_overview_device_id",return_value=2),patch.object(web,"one",return_value={"signal_key":"bms_current","value_decimal":0,"ingest_source":"legacy"}),patch.object(web,"rows",return_value=[]):
                result=core_routes.latest().get_json()
        self.assertNotIn("bms_current",result["values"])

    def test_secondary_cannot_project_shared_bms_metadata(self):
        with patch.object(web,"rows") as read:
            self.assertEqual(web.physical_metadata_reports(2,["bms_current","battery_alarm","battery_fault","battery_bms_type"]),{})
            read.assert_not_called()

    def test_metadata_only_latest_skips_legacy_lookup(self):
        with web.app.test_request_context("/api/v1/latest?keys=bms_current,battery_alarm"), \
             patch.object(web,"selected_overview_device_id",return_value=1), \
             patch.object(web,"current_selected_signal_rows") as legacy, \
             patch.object(web,"physical_metadata_reports",return_value={}):
            self.assertEqual(core_routes.latest().get_json()["values"],{})
            legacy.assert_not_called()

    def test_unrequested_report_does_not_query(self):
        with patch.object(web,"rows") as read:
            self.assertEqual(web.physical_metadata_reports(1,["battery_soc"]),{})
            read.assert_not_called()

    def test_master_report_history_keeps_real_zero_and_rejected_gap(self):
        master=dict(id=1,modbus_address=1,serial_number="SER",device_key="master")
        def rec(raw,ok,second):
            return dict(verified=ok,value_decimal=None,value_text=raw,frame_id=11,poll_id=12,
                        mapping_revision="rev",observed_at_utc=datetime(2026,12,12,1,0,second))
        result=[rec("000F",1,3),rec("0000",0,2),rec("0000",1,1)]
        with web.app.test_request_context("/api/v1/bms/report-history?field=p3_0122&start=2026-12-12T00:00:00Z&end=2026-12-13T00:00:00Z"):
            with patch.object(web,"bms_archive_master",return_value=master),patch.object(web,"rows",return_value=result) as read:
                report=battery_routes.bms_report_history().get_json()
        self.assertEqual([x["value_decimal"] for x in report["points"]],[0,None,15])
        self.assertEqual(report["rejected"],1)
        self.assertFalse(report["physical_meaning_verified"])
        self.assertIsNone(report["points"][1]["frame_id"])
        self.assertIn("e.mapping_revision=b.mapping_revision",read.call_args.args[0])
        self.assertIn("f.start_address+f.requested_count>",read.call_args.args[0])

    def test_module_inventory_keeps_exact_missing_and_excluded_keys(self):
        row=dict(signal_key="bms_1_voltage",unit="В",value_decimal=Decimal(53),quality="good",
                 observed_at_utc=datetime(2026,12,12,1))
        rejected=dict(row,signal_key="bms_2_voltage",quality="bad")
        keys=["bms_1_voltage","bms_2_voltage","bms_3_voltage"]
        with web.app.test_request_context("/api/v1/bms/cells?scope=modules-v1&device=master"):
            with patch.object(web,"bms_archive_master",return_value=dict(id=1,device_key="master")),patch.object(web,"bms_latest_records",return_value=([row,rejected],keys)):
                report=battery_routes.bms_cells().get_json()
        self.assertEqual(report["catalog_count"],3)
        self.assertEqual(report["without_sample"],1)
        self.assertEqual(report["inventory"],{"bms_1_voltage":{"state":"observed"},
            "bms_2_voltage":{"state":"excluded","reason":"quality"},"bms_3_voltage":{"state":"missing"}})

if __name__=="__main__":
    unittest.main()
