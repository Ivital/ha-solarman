from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import energy_net_analytics as m, energy_common_window as common
from standalone import app as web, energy_period_api as period_api, battery_blueprint as battery_routes

T=datetime(2026,12,6)
END=T+timedelta(hours=1)
DEVICES=[dict(id=n,slot_no=n,device_key=f"deye_inverter_{n}") for n in (1,2)]


def result():
    values={(1,"pv"):6,(2,"pv"):3,(1,"load"):2,(2,"load"):4,
            (1,"battery"):-3,(2,"battery"):2,(1,"grid"):1,(2,"grid"):-1}
    return common.estimate_window(
        {k:[(T+timedelta(minutes=i),D(v)) for i in range(61)] for k,v in values.items()},T,END)


class NetAnalyticsTests(unittest.TestCase):
    def test_estimate_is_not_branch_sum_or_certified_cycle(self):
        r=m.summarize(result(),D("30.72"))
        self.assertEqual(r["state"],"estimated")
        self.assertAlmostEqual(r["net_charge_kwh"],D(1))
        self.assertEqual(r["net_discharge_kwh"],0)
        self.assertAlmostEqual(r["gross_branch_throughput_kwh"],D(5))
        self.assertAlmostEqual(r["opposing_flow_turnover_kwh"],D(4))
        self.assertAlmostEqual(r["equivalent_cycles_estimate"],D(1)/D("61.44"))
        self.assertAlmostEqual(r["balance_residual_kwh"],D(2))
        for key in ("aggregation_verified","physical_loss_verified","physical_efficiency_verified","physical_capacity_verified"):
            self.assertFalse(r[key])
        self.assertIsNone(m.summarize(result(),None)["equivalent_cycles_estimate"])

    def test_no_coverage_is_not_zero(self):
        r=m.summarize(common.estimate_window({},T,END),D(30))
        self.assertEqual(r["state"],"unavailable")
        self.assertEqual(r["coverage_pct"],0)
        self.assertIsNone(r["net_throughput_kwh"])
        self.assertIsNone(r["equivalent_cycles_estimate"])

    def test_separate_readonly_snapshot_and_future_cutoff(self):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value=[{"utc":END}]
        with patch.object(m,"audit",return_value=result()) as audit:
            r=m.load_day(lambda:db,DEVICES,T,END+timedelta(hours=1),None)
            self.assertEqual(r["state"],"estimated")
            self.assertEqual(audit.call_args.args[3],END)
            self.assertTrue(audit.call_args.kwargs["common_only"])
            self.assertFalse(audit.call_args.kwargs["include_hours"])
            self.assertEqual(r["performance"]["select_calls"],1)
            self.assertGreaterEqual(r["performance"]["other_ms"],0)
            self.assertGreaterEqual(r["performance"]["total_before_close_ms"],0)
            self.assertEqual(cur.execute.call_args_list[0].args[0],"START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            self.assertIn("MAX_EXECUTION_TIME",cur.execute.call_args_list[1].args[0])
            db.rollback.assert_called_once()
            db.close.assert_called_once()
        cur.fetchall.return_value=[{"utc":T}]
        with patch.object(m,"audit") as audit:
            self.assertEqual(m.load_day(lambda:db,DEVICES,T,END,None)["reason"],"future_or_empty_day")
            audit.assert_not_called()

    def test_background_rollup_budget_is_explicit_and_bounded(self):
        db=MagicMock()
        db.cursor.return_value.__enter__.return_value.fetchall.return_value=[{"utc":END}]
        payload={**result(),"streams":[],"load_profile":{}}
        from standalone import energy_period_rollup as roll
        for seconds,background,passes in ((9,False,False),(9,True,True),(14,True,False)):
            with patch.object(m,"monotonic",side_effect=[0,0,0,0,0,seconds]), \
                 patch.object(m,"audit",return_value=payload), \
                 patch.object(roll,"source_signature",return_value="a"*64):
                if passes:
                    report=m.load_day(lambda:db,DEVICES,T,END,None,include_provenance=True,include_load_profile=True,background_rollup=background)
                    self.assertEqual(report["state"],"estimated")
                else:
                    with self.assertRaises(TimeoutError):
                        m.load_day(lambda:db,DEVICES,T,END,None,include_provenance=True,include_load_profile=True,background_rollup=background)
        with self.assertRaises(ValueError):
            m.load_day(lambda:db,DEVICES,T,END,None,background_rollup=True)
        self.assertEqual(m.INTERACTIVE_DAY_BUDGET_SECONDS,8)
        self.assertEqual(m.ROLLUP_DAY_BUDGET_SECONDS,13)

    def test_api_opt_in_period_and_failure_preserves_old_report(self):
        with patch.object(web,"parallel_registered_devices",return_value=DEVICES), \
             patch.object(web,"hourly_counter_rows",return_value=[]), \
             patch.object(web,"hourly_battery_sample_rows",return_value=[]), \
             patch.object(web,"profile_counter_rows",return_value=[]), \
             patch.object(web,"battery_sample_rows",return_value=[]), \
             patch.object(m,"load_day",return_value=m.summarize(result(),None)) as load, \
             patch.object(period_api,"load_period",return_value={"state":"estimated","source":"stored_daily_rollups"}) as load_period:
            for period,opt_in in (("day",False),("month",True),("year",True),("day",True)):
                with web.app.test_request_context("/api/v1/battery/analytics?date=2026-12-06&period="+period+("&net=1" if opt_in else "")):
                    r=battery_routes.battery_analytics().get_json()
                    self.assertEqual(r["counter_scope"],"single_device_report")
                    self.assertFalse(r["aggregation_verified"])
                    self.assertIsNone(r["system_equivalent_full_cycles"])
                    if not opt_in:
                        self.assertNotIn("common_energy_estimate",r)
                    elif period!="day":
                        self.assertEqual(r["common_energy_estimate"]["source"],"stored_daily_rollups")
                    else:
                        self.assertEqual(r["common_energy_estimate"]["state"],"estimated")
            load.assert_called_once()
            self.assertEqual([c.args[3] for c in load_period.call_args_list],["month","year"])
            load.side_effect=TimeoutError("test budget")
            with web.app.test_request_context("/api/v1/battery/analytics?date=2026-12-06&period=day&net=1"):
                r=battery_routes.battery_analytics().get_json()
                self.assertEqual(r["common_energy_estimate"]["state"],"unavailable")
                self.assertIsNone(r["summary"]["charge_kwh"])

if __name__=="__main__":
    unittest.main()
