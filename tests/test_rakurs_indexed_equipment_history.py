"""Keep single-device history on the exact existing composite key."""
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/rakurs"))
from standalone import app as web, core_blueprint, parallel_blueprint, weather_pv_blueprint

END = datetime(2026, 12, 19, 23, 33, 57, 217908)
START = END - timedelta(days=1)
KEY = "inverter_temperature"
ROW = {"observed_at_utc": END, "value_decimal": Decimal("0"), "raw_value": 0,
       "quality": "good", "unit": "°C"}
SIGNAL = {"signal_key": KEY, "label_uk": "Температура", "unit": "°C"}


class EquipmentHistoryIndexTests(unittest.TestCase):
    def test_device_archive_anchor_constant_index_seeks_all_signal_ids(self):
        ids = list(range(1, 70))
        for device, latest in ((21, END), (22, END + timedelta(microseconds=7))):
            with self.subTest(device=device), \
                 patch.object(web, "rows", return_value=[{"id":i} for i in ids]) as read, \
                 patch.object(web, "one", side_effect=[{"stamp":None},
                     {"stamp":latest}, {"stamp":START}]) as one:
                self.assertEqual(web.device_archive_end(device),latest)
            read.assert_called_once_with("SELECT id FROM rakurs_signals ORDER BY id")
            seen=[]
            self.assertEqual(one.call_count,3)
            for call in one.call_args_list:
                sql,params=call.args
                n=len(params)//2
                self.assertLessEqual(n,32)
                self.assertEqual(sql.count("MAX(observed_at_utc)"),n)
                self.assertEqual(sql.count("FORCE INDEX (PRIMARY)"),n)
                self.assertEqual(sql.count("WHERE device_id=%s AND signal_id=%s"),n)
                self.assertEqual(list(params[::2]),[device]*n)
                self.assertNotIn("UTC_TIMESTAMP",sql)
                seen.extend(params[1::2])
            self.assertEqual(seen,ids)

    def test_device_archive_anchor_empty_and_fail_closed(self):
        with patch.object(web,"rows",return_value=[]) as rows,patch.object(web,"one") as one:
            self.assertIsNone(web.device_archive_end(None))
            rows.assert_not_called()
            self.assertIsNone(web.device_archive_end(21))
            one.assert_not_called()
        with patch.object(web,"rows",return_value=[{"id":1}]), \
             patch.object(web,"one",return_value={"stamp":None}):
            self.assertIsNone(web.device_archive_end(22))
        with patch.object(web,"rows",return_value=[{"id":1}]), \
             patch.object(web,"one",side_effect=web.pymysql.err.OperationalError(2013,"lost")):
            with self.assertRaises(web.pymysql.MySQLError):
                web.device_archive_end(22)

    def test_both_slots_full_and_compact_use_bounded_primary_key(self):
        for device in (21, 22):
            for wire in ("full", "compact-v1"):
                with self.subTest(device=device, wire=wire), web.app.test_request_context(
                    "/api/v1/history", query_string={"key": KEY, "hours": 24, "anchor": "latest",
                                                     "resolution": "auto", "format": wire}
                ), patch.object(web, "selected_overview_device_id", return_value=device), \
                     patch.object(web, "device_archive_end", return_value=END) as anchor, \
                     patch.object(web, "one", side_effect=[SIGNAL, {"n": 1}]) as one, \
                     patch.object(web, "rows", return_value=[ROW]) as rows:
                    report = core_blueprint.history().get_json()
                    anchor.assert_called_once_with(device)
                    self.assertEqual(report["primary_device_id"], device)
                    self.assertEqual(report["sample_count"], 1)
                    for call in one.call_args_list + rows.call_args_list:
                        sql, params = call.args
                        self.assertIn("FORCE INDEX (PRIMARY)", sql)
                        self.assertEqual(params[:2], (device, KEY))
                        self.assertIn("m.device_id=%s", sql)
                        self.assertIn("s.signal_key=%s", sql)
                    self.assertEqual(one.call_args.args[1], (device, KEY, START, END))
                    self.assertEqual(rows.call_args.args[1], (device, KEY, START, END, web.MAX_HISTORY))
                    point = report["points"][0]
                    if wire == "compact-v1":
                        point = dict(zip(report["columns"], point))
                    self.assertEqual(point["value_decimal"], "0")
                    self.assertEqual(point["observed_at_utc"], web.serialize(END))

    def test_extrema_query_index_and_microsecond_bounds(self):
        point = {**ROW, "bucket_id": 239}
        # Also keep chart_points usable by offline read-only acceptance tools
        # without a Flask request or application context.
        with patch.object(web, "one", return_value={"n": 3011}) as one, \
             patch.object(web, "rows", return_value=[point]) as rows:
            report = web.chart_points(22, KEY, START, END)
        self.assertEqual(report["resolution"], "extrema")
        self.assertEqual(report["sample_count"], 3011)
        self.assertIn("FORCE INDEX (PRIMARY)", one.call_args.args[0])
        sql, params = rows.call_args.args
        self.assertIn("FORCE INDEX (PRIMARY)", sql)
        self.assertIn("ROW_NUMBER()", sql)
        self.assertEqual(params[0], START)
        self.assertEqual(params[2:], (22, KEY, START, END))
        self.assertEqual(report["points"][0]["value_decimal"], "0")

    def test_absent_signal_does_not_scan_archive_or_substitute_device(self):
        with web.app.test_request_context("/api/v1/history?key=inverter_temperature&resolution=auto"), \
             patch.object(web, "selected_overview_device_id", return_value=22), \
             patch.object(web, "one", return_value=None) as one, \
             patch.object(web, "rows") as rows, patch.object(web, "device_archive_end") as anchor:
            report = core_blueprint.history().get_json()
        self.assertEqual(report["primary_device_id"], 22)
        self.assertIsNone(report["signal"])
        self.assertEqual(report["points"], [])
        self.assertIn("FORCE INDEX (PRIMARY)", one.call_args.args[0])
        rows.assert_not_called()
        anchor.assert_not_called()

    def test_raw_parallel_and_range_neighbor_paths(self):
        stamp = web.serialize(END)
        lo = web.serialize(START)
        for route, call in (
            ("/api/v1/parallel/history?key="+KEY+"&hours=24&anchor=latest", parallel_blueprint.parallel_device_history),
            ("/api/v1/history/range?key="+KEY+"&start="+lo+"&end="+stamp, weather_pv_blueprint.history_range),
            ("/api/v1/history/range?key="+KEY+"&start="+lo+"&end="+stamp+"&around="+stamp, weather_pv_blueprint.history_range),
            ("/api/v1/history/range?key="+KEY+"&start="+lo+"&end="+stamp+"&before="+stamp, weather_pv_blueprint.history_range),
        ):
            with self.subTest(route=route), web.app.test_request_context(route), \
                 patch.object(web, "selected_overview_device_id", return_value=22), \
                 patch.object(web, "parallel_selected_device", return_value={"id":22,"device_key":"deye_inverter_2"}), \
                 patch.object(web, "device_archive_end", return_value=END), \
                 patch.object(web, "rows", return_value=[dict(ROW)]) as rows:
                self.assertEqual(call().status_code, 200)
                for read in rows.call_args_list:
                    sql, params = read.args
                    self.assertIn("FORCE INDEX (PRIMARY)", sql)
                    self.assertEqual(params[:2], (22, KEY))
                    self.assertIn("m.observed_at_utc",sql)

    def test_error_stays_503_and_has_safe_stage_diagnostics(self):
        with web.app.test_request_context("/api/v1/history?key="+KEY+"&device=deye_inverter_2"), \
             patch.object(web,"selected_overview_device_id",return_value=22), \
             patch.object(web,"one",side_effect=web.pymysql.err.OperationalError(2013,"private SQL detail")), \
             self.assertLogs(web.LOGGER,level="WARNING") as captured:
            try:
                core_blueprint.history()
            except web.pymysql.MySQLError as exc:
                response,status=web.database_error(exc)
            else:
                self.fail("Database failure must propagate")
        self.assertEqual(status,503)
        self.assertEqual(response.get_json()["data_source"],"mysql")
        self.assertIn("mysql_errno=2013",captured.output[0])
        self.assertIn("history_signal:",captured.output[0])
        self.assertNotIn("private SQL detail",captured.output[0])
        self.assertNotIn("deye_inverter_2",captured.output[0])


if __name__ == "__main__":
    unittest.main()
