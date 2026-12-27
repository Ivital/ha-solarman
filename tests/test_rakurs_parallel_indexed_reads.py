"""Regression for the live-accepted bounded archive and comparison paths."""
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import app as web, parallel_blueprint as parallel_routes

DEVICES=[{"id":1,"device_key":"deye_inverter_1","slot_no":1},
         {"id":2,"device_key":"deye_inverter_2","slot_no":2}]
AT=datetime(2026,12,16,10,30,59,526284)
START=AT-timedelta(days=1)

class ParallelIndexedReadsTests(unittest.TestCase):
    def test_explicit_comparison_skips_max_and_preserves_samples(self):
        data=[{"t":AT,"device_id":1,"signal_key":"pv_power","v":Decimal("1.2")}]
        with web.app.test_request_context("/api/v1/parallel/comparison?start="+START.isoformat()+"Z&end="+AT.isoformat()+"Z"), \
             patch.object(web,"parallel_registered_devices",return_value=DEVICES), \
             patch.object(web,"one",side_effect=AssertionError("full archive scan")), \
             patch.object(web,"rows",return_value=data) as read:
            result=parallel_routes.parallel_comparison().get_json()
        self.assertEqual(result["end"],AT.isoformat()+"Z")
        self.assertEqual(result["start"],START.isoformat()+"Z")
        self.assertEqual(len(result["frames"]),1)
        self.assertEqual(result["frames"][0]["v"][4],"1.2")
        sql,params=read.call_args.args
        self.assertEqual(params[-4:],(2,START,AT,"pv_power"))
        self.assertEqual(len(params),24)                       # 2 devices x 3 signals x (device,start,end,key)
        self.assertEqual(sql.count("FORCE INDEX (PRIMARY)"),6)
        self.assertNotIn("device_id IN",sql)

    def test_default_window_uses_indexed_latest_per_device_and_signal(self):
        data=[{"t":AT,"device_id":2,"signal_key":"pv_power","v":Decimal("0.5")},
              {"t":AT-timedelta(seconds=30),"device_id":1,"signal_key":"pv_power","v":Decimal("1.2")}]
        with web.app.test_request_context("/api/v1/parallel/comparison"), \
             patch.object(web,"parallel_registered_devices",return_value=DEVICES), \
             patch.object(web,"one",return_value={"t":AT}) as one, \
             patch.object(web,"rows",return_value=data):
            result=parallel_routes.parallel_comparison().get_json()
        sql,params=one.call_args.args
        self.assertEqual(sql.count("ORDER BY m.observed_at_utc DESC LIMIT 1"),6)
        self.assertEqual(sql.count("FORCE INDEX (PRIMARY)"),6)
        self.assertTrue(sql.startswith("SELECT MAX(x.t) AS t FROM ("))
        self.assertEqual(params[:2],(1,"inverter_temperature"))
        self.assertEqual(result["end"],AT.isoformat()+"Z")
        self.assertEqual(result["start"],START.isoformat()+"Z")
        self.assertEqual(len(result["frames"]),2)

    def test_empty_explicit_window_checks_existence_without_max(self):
        url="/api/v1/parallel/comparison?start="+START.isoformat()+"Z&end="+AT.isoformat()+"Z"
        for present in (None,{"present":1}):
            with self.subTest(present=present), web.app.test_request_context(url), \
                 patch.object(web,"parallel_registered_devices",return_value=DEVICES), \
                 patch.object(web,"rows",return_value=[]), \
                 patch.object(web,"one",return_value=present) as one:
                result=parallel_routes.parallel_comparison().get_json()
            self.assertIn("LIMIT 1",one.call_args.args[0])
            self.assertNotIn("MAX(",one.call_args.args[0])
            self.assertEqual(result["frames"],[])
            self.assertEqual(result["end"],AT.isoformat()+"Z" if present else None)

    def test_archive_prior_seeks_numeric_id_and_preserves_missing_and_bad_rows(self):
        sample={"device_id":1,"signal_id":91,"signal_key":"pv1_power","unit":"кВт",
                "observed_at_utc":AT-timedelta(microseconds=7),"value_decimal":None,
                "quality":"bad","ingest_source":"rakurs_verified_decoder",
                "archive_evidence_state":"missing_or_mismatched"}
        with web.app.test_request_context("/api/v1/parallel/frame?group=mppt&mode=prior&at="+AT.isoformat()+"Z"), \
             patch.object(web,"parallel_registered_devices",return_value=DEVICES), \
             patch.object(web,"rows",side_effect=[[{"id":91,"signal_key":"pv1_power"}],[dict(sample)]]) as read:
            result=parallel_routes.parallel_archive_frame().get_json()
        self.assertEqual(read.call_count,2)
        sql,params=read.call_args.args
        self.assertEqual(sql.count("FORCE INDEX (PRIMARY)"),2)
        self.assertIn("x.signal_id=%s",sql)
        self.assertIn("archive_evidence_state",sql)
        self.assertEqual(params,(1,91,AT-timedelta(seconds=90),AT,2,91,AT-timedelta(seconds=90),AT))
        row=result["devices"][0]["values"]["pv1_power"]
        self.assertIsNone(row["value_decimal"])
        self.assertEqual(row["quality"],"bad")
        self.assertEqual(row["cursor_lag_us"],7)
        self.assertEqual(row["archive_evidence_state"],"missing_or_mismatched")
        self.assertEqual(result["devices"][1]["values"],{})

    def test_no_registered_signals_does_not_generate_empty_union(self):
        with web.app.test_request_context("/api/v1/parallel/frame?group=mppt&mode=prior&at="+AT.isoformat()+"Z"), \
             patch.object(web,"parallel_registered_devices",return_value=DEVICES), \
             patch.object(web,"rows",return_value=[]) as read:
            result=parallel_routes.parallel_archive_frame().get_json()
        read.assert_called_once()
        self.assertEqual([d["values"] for d in result["devices"]],[{},{}])

if __name__=="__main__":
    unittest.main()
