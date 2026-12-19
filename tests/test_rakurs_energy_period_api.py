from datetime import datetime, timedelta
from decimal import Decimal as D
import unittest
from unittest.mock import MagicMock,patch
from test_rakurs_energy_period_rollup import DAY,record,devices,bindings
from standalone import energy_period_api as api
from standalone import energy_period_rollup as rollup
from standalone import app as web, battery_blueprint as battery_routes, parallel_blueprint as parallel_routes


class PeriodAPITests(unittest.TestCase):
    def test_read_only_three_selects_and_current_provenance(self):
        ds=devices()
        bs=bindings()
        signature=rollup.source_signature(ds,bs)
        now=rollup.utc_midnight(DAY+timedelta(days=2))+timedelta(hours=1)
        records=[record(DAY,signature=signature)]
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value=[{"utc":now}]
        def select(query,dev,**kw):
            self.assertTrue(kw["common_only"])
            query("SELECT bindings")
            return {(b["device_id"],b["channel"]):b for b in bs}
        def read(query,start,end,as_of,sig):
            self.assertEqual(sig,signature)
            self.assertEqual(as_of,now)
            query("SELECT rollups")
            return records
        with patch.object(api,"select_bindings",side_effect=select),patch.object(api,"read_records",side_effect=read):
            for period in ("month","year"):
                result=api.load_period(lambda:db,ds,DAY,period,D(30))
                self.assertEqual(result["source"],"stored_daily_rollups")
                self.assertEqual(result["net_throughput_kwh"],D(3))
                self.assertEqual(result["available_days"],1)
                self.assertEqual(result["performance"]["select_calls"],3)
                self.assertEqual(result["cutoff_lag_seconds"],90000)
                self.assertFalse(result["aggregation_verified"])
        self.assertEqual(db.rollback.call_count,2)
        self.assertEqual(db.close.call_count,2)
        self.assertTrue(all(c.args[0].startswith(("SELECT ","START TRANSACTION")) for c in cur.execute.call_args_list))

    def test_battery_fast_period_no_raw_scan_and_honest_missing_day(self):
        ds=devices()
        d=DAY+timedelta(days=2)
        now=rollup.utc_midnight(d)+timedelta(hours=12)
        result=rollup.aggregate([record(DAY),record(d,hours=6)],DAY,"month",now,D(30))
        result.update(source="stored_daily_rollups",cutoff_lag_seconds=D(21600))
        with patch.object(web,"parallel_registered_devices",return_value=ds), \
             patch.object(web,"battery_sample_rows",side_effect=AssertionError("raw stats")), \
             patch.object(web,"profile_counter_rows",side_effect=AssertionError("raw counters")), \
             patch.object(api,"load_period",return_value=result) as read:
            with web.app.test_request_context("/api/v1/battery/analytics?date=2026-12-01&period=month&rollup_only=1&capacity_kwh=30"):
                data=battery_routes.battery_analytics().get_json()
            self.assertEqual(data["method"],"battery_period_rollup_view_v1")
            self.assertEqual(data["counter_scope"],"not_included")
            self.assertEqual(data["statistics_scope"],"not_included")
            self.assertFalse(data["physical_efficiency_verified"])
            rows=data["daily_rows"]
            self.assertEqual([r["coverage_state"] for r in rows],["full","missing","partial"])
            self.assertIsNone(rows[1]["net_charge_kwh"])
            self.assertIsNone(rows[1]["net_discharge_kwh"])
            self.assertEqual(D(rows[2]["elapsed_seconds"]),43200)
            self.assertEqual(D(rows[2]["covered_seconds"]),21600)
            self.assertEqual(read.call_count,1)
        for period in ("month","year"):
            with patch.object(web,"parallel_registered_devices",return_value=ds), \
                 patch.object(web,"battery_sample_rows",side_effect=TimeoutError), \
                 patch.object(api,"load_period",return_value=result):
                with web.app.test_request_context(f"/api/v1/battery/analytics?date=2026-12-01&period={period}&net=1&method=branch-calendar-v1"):
                    data=battery_routes.battery_analytics().get_json()
                self.assertEqual(data["detail_state"],"statistics_unavailable")
                self.assertEqual(data["state"],"estimated")

    def test_mapping_failure_closes_snapshot_without_reading_rollups(self):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value=[{"utc":rollup.utc_midnight(DAY)}]
        with patch.object(api,"select_bindings",return_value={}),patch.object(api,"read_records") as read:
            with self.assertRaises(ValueError):
                api.load_period(lambda:db,devices(),DAY,"month",None)
            read.assert_not_called()
        db.rollback.assert_called_once()
        db.close.assert_called_once()

class OverviewGridSourceTests(unittest.TestCase):
    KEYS = ("grid_l1_voltage", "grid_l2_voltage", "grid_l3_voltage", "grid_frequency")

    def test_opt_in_snapshot_requests_all_grid_channels(self):
        ds = [{"id": 1, "device_key": "deye_inverter_1"}]
        with patch.object(web, "rows", return_value=[]) as read, \
             patch.object(web, "physical_field_reports", return_value=[]):
            web.parallel_latest_batch(ds, include_mppt=True, include_generator=True)
            self.assertTrue(set(self.KEYS) <= set(read.call_args_list[0].args[1]))
            read.reset_mock()
            web.parallel_latest_batch(ds)
            self.assertFalse(set(self.KEYS) & set(read.call_args_list[0].args[1]))

    def test_overview_archive_queries_grid_channels_in_both_modes(self):
        ds = [{"id": 1, "device_key": "deye_inverter_1", "slot_no": 1}]
        for mode in ("exact", "prior"):
            with patch.object(web, "parallel_registered_devices", return_value=ds), \
                 patch.object(web, "rows", return_value=[]) as read, \
                 patch("standalone.gen_history.archive_frame", return_value={}):
                with web.app.test_request_context(
                    "/api/v1/parallel/frame?group=overview&mode="+mode+"&at=2026-12-14T22:27:17Z"
                ):
                    payload=parallel_routes.parallel_archive_frame().get_json()
                self.assertTrue(set(self.KEYS) <= set(read.call_args_list[0].args[1]))
                self.assertEqual(payload["devices"][0]["values"], {})
                self.assertFalse(payload["aggregate_verified"])


if __name__=="__main__":
    unittest.main()
