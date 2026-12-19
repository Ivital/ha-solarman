"""V170.5 advisory planning: common AC boundary, power caps, gaps and history."""
from datetime import datetime,timedelta,date
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.battery_planning import plan
from standalone import app as web, battery_blueprint as battery_routes
from standalone import counter_estimates as ce
T=datetime(2026,12,10)
def fixture(load,pv):
    return [{"start":T+timedelta(hours=i),"end":T+timedelta(hours=i+1),"load_kwh":l,"pv_kwh":v}
            for i,(l,v) in enumerate(zip(load,pv))]
def params(**kw):
    return dict(dict(capacity_kwh=30.72,initial_soc=100,reserve_soc=20,
        charge_efficiency=.9,discharge_efficiency=.9,pv_dc_to_ac_efficiency=.8,
        grid_charge_kw=5,battery_charge_limit_kw=5,battery_discharge_limit_kw=5,
        charge_hours=2,load_factor=1,pv_input_scope="dc_pv_potential"),**kw)

class PlanningTests(unittest.TestCase):
    def test_dc_conversion_and_manual_ac(self):
        h=fixture([4],[5])
        r=plan(h,params())
        self.assertEqual(r["summary"]["pv_ac_equivalent_kwh"],4)
        self.assertAlmostEqual(r["summary"]["end_soc"],100)
        r=plan(h,params(pv_input_scope="manual_ac_equivalent"))
        self.assertEqual(r["summary"]["pv_ac_equivalent_kwh"],5)
        self.assertEqual(r["summary"]["excess_pv_kwh"],1)

    def test_discharge_cap_not_solved_by_capacity(self):
        r=plan(fixture([9],[0]),params(battery_discharge_limit_kw=4))
        self.assertEqual(r["state"],"grid_support_required")
        self.assertFalse(r["summary"]["power_feasible"])
        self.assertAlmostEqual(r["summary"]["grid_support_kwh"],5.4)
        self.assertEqual(r["summary"]["first_grid_support_at"],T)
        self.assertEqual(r["hours"][0]["stored_discharge_kwh"],4)

    def test_charge_cap_limits_pv_and_precharge(self):
        r=plan(fixture([0],[20]),params(initial_soc=30,battery_charge_limit_kw=2))
        self.assertEqual(r["hours"][0]["stored_charge_kwh"],2)
        self.assertAlmostEqual(r["summary"]["effective_grid_charge_kw"],2/.9)
        self.assertAlmostEqual(r["summary"]["excess_pv_kwh"],16-2/.9)
        r=plan(fixture([4]*4,[0]*4),params(initial_soc=20,battery_charge_limit_kw=2))
        self.assertFalse(r["summary"]["window_feasible"])
        self.assertAlmostEqual(r["summary"]["grid_charge_possible_kwh"],4/.9)

    def test_reserve_and_48_hour_horizon(self):
        r=plan(fixture([2]*48,[0]*48),params())
        self.assertEqual(r["summary"]["horizon_hours"],48)
        self.assertFalse(r["summary"]["capacity_feasible"])
        self.assertAlmostEqual(r["summary"]["end_soc"],20)
        self.assertGreater(r["summary"]["grid_support_kwh"],0)
        self.assertFalse(r["control_commands"])
        self.assertFalse(r["physical_limits_verified"])

    def test_multiple_grid_windows_preserve_ac_and_dc_energy(self):
        from standalone.battery_planning import parse_grid_windows
        windows=parse_grid_windows("0-1:5,2-3:4",4)
        h=fixture([2,2,3,2],[0,0,0,0])
        r=plan(h,params(initial_soc=20,charge_hours=0,grid_windows=windows))
        self.assertEqual(r["summary"]["grid_window_hours"],2)
        self.assertAlmostEqual(r["summary"]["horizon_grid_import_kwh"],9)
        self.assertAlmostEqual(r["summary"]["horizon_grid_charge_kwh"],4)
        self.assertAlmostEqual(r["hours"][0]["grid_direct_load_kwh"],2)
        self.assertAlmostEqual(r["hours"][0]["stored_charge_kwh"],2.7)
        self.assertAlmostEqual(r["hours"][2]["stored_charge_kwh"],.9)
        self.assertLessEqual(r["hours"][1]["stored_discharge_kwh"],5)
        for hour in r["hours"]:
            self.assertAlmostEqual(hour["pv_ac_equivalent_kwh"]+hour["grid_import_kwh"]+
                hour["stored_discharge_kwh"]*.9+hour["grid_support_kwh"],
                hour["scenario_load_kwh"]+hour["stored_charge_kwh"]/.9+hour["excess_pv_kwh"])
        self.assertFalse(r["physical_limits_verified"])
        self.assertFalse(r["control_commands"])

    def test_strict_hourly_inputs(self):
        from standalone.battery_planning import parse_hour_values,parse_grid_windows
        self.assertEqual(parse_hour_values("0:0,2:4.25",3,40),{0:0,2:4.25})
        for text in ("0:1,0:2","3:1","1:-1","1:NaN","1:41"):
            with self.assertRaises(ValueError):parse_hour_values(text,3,40)
        for text in ("0-2:5,1-3:5","0-4:5","2-2:5","0-1:41"):
            with self.assertRaises(ValueError):parse_grid_windows(text,3)
        self.assertEqual(parse_grid_windows("0-1:3,1-2:4",3)[1]["start_hour"],1)

    def test_hourly_api_preserves_missing_pv_and_manual_zero(self):
        from standalone import counter_calendar as cc
        def history(_history,target,_results,_errors,_minimum):
            return [{"start":lo,"end":hi,"load_kwh":2,"history_samples":7} for lo,hi,*_ in target]
        q=("/api/v1/battery/night-plan?date=2026-12-10&period=day&method=site-plan-v1"
           "&capacity_kwh=30.72&initial_soc=80&reserve_soc=20&grid_charge_kw=5"
           "&charge_hours=2&battery_charge_limit_kw=5&battery_discharge_limit_kw=5"
           "&start_hour=6&horizon_hours=3&history_days=7&pv_mode=hourly"
           "&grid_windows=0-1:3,2-3:4&hourly_load=0:0&hourly_pv=0:0,2:1")
        with patch.object(web,"parallel_registered_devices",return_value=[]),patch.object(ce,"load_estimates",return_value=(T,{},{})),patch.object(cc,"branch_night_history",side_effect=history):
            for suffix in ("",",1:0"):
                with web.app.test_request_context(q+suffix):
                    r=battery_routes.battery_night_plan().get_json()
                self.assertEqual(r["hours"][0]["load_kwh"],0)
                self.assertEqual(r["hours"][0]["load_source"],"explicit_hourly_override")
                self.assertEqual(r["input_coverage"]["manual_load_hours"],1)
                self.assertEqual(r["input_coverage"]["missing_pv_hours"],0 if suffix else 1)
                self.assertEqual(r["summary"] is not None,bool(suffix))
                if suffix:self.assertEqual(r["summary"]["grid_window_hours"],2)

    def test_full_manual_scenario_skips_archive(self):
        q=("/api/v1/battery/night-plan?date=2026-12-10&period=day&method=site-plan-v1"
           "&capacity_kwh=30.72&initial_soc=80&reserve_soc=20&grid_charge_kw=5"
           "&charge_hours=0&battery_charge_limit_kw=5&battery_discharge_limit_kw=5"
           "&start_hour=6&horizon_hours=3&history_days=30&pv_mode=hourly"
           "&grid_windows=0-1:3,2-3:4&hourly_load=0:0,1:2,2:3&hourly_pv=0:0,1:0,2:1")
        with patch.object(web,"parallel_registered_devices",return_value=[]),patch.object(ce,"load_estimates") as load:
            with web.app.test_request_context(q):
                r=battery_routes.battery_night_plan().get_json()
        load.assert_not_called()
        self.assertEqual(r["input_coverage"],{"history_hours":0,"manual_load_hours":3,"missing_load_hours":0,"missing_pv_hours":0})
        self.assertEqual(r["summary"]["grid_window_hours"],2)
        self.assertEqual(r["hours"][0]["load_kwh"],0)

    def test_missing_not_zero_and_invalid_inputs(self):
        r=plan(fixture([None],[0]),params())
        self.assertEqual(r["state"],"insufficient_data")
        self.assertIsNone(r["summary"])
        for h,p in ((fixture([1],[0]),params(grid_charge_kw=1000)),
                    (fixture([1],[-1]),params()),
                    (fixture([1],[0]),params(pv_input_scope="unknown"))):
            with self.assertRaises(ValueError):plan(h,p)

    def test_no_lookahead_and_strict_joint_history_api(self):
        # Explicit history boundaries, including the requested calendar horizon.
        h=web.night_history_bounds(T,date(2026,12,10),days=30)
        self.assertEqual(len(h),720)
        self.assertEqual(h[-1][1],web.profile_bounds(T,"day")[0][0])
        def history(_history,target,_results,_errors,_minimum):
            return [{"start":lo,"end":hi,"load_kwh":1,"history_samples":7}
                    for lo,hi,*_ in target]
        from standalone import counter_calendar as cc
        q=("/api/v1/battery/night-plan?date=2026-12-10&period=day&method=site-plan-v1"
           "&capacity_kwh=30.72&initial_soc=100&reserve_soc=20&grid_charge_kw=5"
           "&charge_hours=2&battery_charge_limit_kw=5&battery_discharge_limit_kw=5"
           "&start_hour=18&horizon_hours=30&history_days=14&pv_mode=zero")
        with patch.object(web,"parallel_registered_devices",return_value=[]),patch.object(ce,"load_estimates",return_value=(T,{},{})) as load,patch.object(cc,"branch_night_history",side_effect=history):
            with web.app.test_request_context(q):
                r=battery_routes.battery_night_plan().get_json()
        self.assertTrue(load.call_args.kwargs["site_counters"])
        self.assertEqual(len(load.call_args.args[4]),336)
        self.assertEqual(r["summary"]["horizon_hours"],30)
        self.assertEqual(r["history_days"],14)
        self.assertEqual(r["parameters"]["pv_input_scope"],"zero")
        self.assertFalse(r["control_commands"])

    def test_missing_history_manual_assumption_is_opt_in(self):
        from standalone import counter_calendar as cc
        from standalone import pv_forecast as forecast
        def history(_history,target,_results,_errors,_minimum):
            return [{"start":lo,"end":hi,"load_kwh":None if i==0 else 2,
                     "history_samples":1 if i==0 else 4} for i,(lo,hi,*_) in enumerate(target)]
        q=("/api/v1/battery/night-plan?date=2026-12-10&period=day&method=site-plan-v1"
           "&capacity_kwh=30.72&initial_soc=75&reserve_soc=20&grid_charge_kw=5"
           "&charge_hours=4&battery_charge_limit_kw=5&battery_discharge_limit_kw=5"
           "&start_hour=6&horizon_hours=24&pv_mode=")
        with patch.object(web,"parallel_registered_devices",return_value=[]),patch.object(ce,"load_estimates",return_value=(T,{},{})),patch.object(cc,"branch_night_history",side_effect=history),patch.object(forecast,"peek_forecast",return_value={"state":"not_configured"}):
            for suffix in ("zero","zero&missing_load_kw=4","cached&missing_load_kw=4"):
                with web.app.test_request_context(q+suffix):
                    r=battery_routes.battery_night_plan().get_json()
                self.assertEqual(r["input_coverage"]["history_hours"],23)
                if suffix=="zero":
                    self.assertIsNone(r["summary"])
                    self.assertEqual(r["input_coverage"]["missing_load_hours"],1)
                else:
                    self.assertEqual(r["input_coverage"]["manual_load_hours"],1)
                    self.assertEqual(r["hours"][0]["load_source"],"explicit_manual_assumption")
                    self.assertEqual(r["hours"][0]["history_samples"],1)
                    self.assertEqual(r["hours"][0]["load_kwh"],4)
                    if suffix.startswith("cached"):
                        self.assertIsNone(r["summary"])
                        self.assertEqual(r["forecast_state"],"not_configured")
                        self.assertEqual(r["input_coverage"]["missing_pv_hours"],24)
                    else:
                        self.assertIsNotNone(r["summary"])



    def test_tou_archive_observation_not_control(self):
        devices=[dict(slot_no=i,id=i,device_key=f"deye_inverter_{i}",kind="inverter",
                      model="SUN-20K-SG05LP3-EU-SM2",member_verified=1,transport_verified=1) for i in (1,2)]
        def records(device_id):
            return [dict(field_key=k,physical_verified=1,age_seconds=240,
                         binding_active=1,binding_fc=3,binding_start=117,binding_count=1,
                         value_text=None,value_decimal=20 if k=="p3_0035" else 1,
                         unit="%",observed_at_utc=T,evidence_poll_id=1,evidence_frame_id=2,
                         evidence_mapping_revision="a"*64)
                    for k in (*web.TOU_SETTINGS_KEYS,*web.TOU_BMS_KEYS)]
        with patch.object(web,"parallel_registered_devices",return_value=devices),patch.object(web,"latest_modbus_fields",side_effect=records):
            with web.app.test_request_context("/api/v1/battery/tou-settings"):
                r=battery_routes.battery_tou_settings().get_json()
        self.assertTrue(r["schedule_values_match"])
        self.assertFalse(r["schedule_verified"])
        self.assertFalse(r["grid_availability_verified"])
        self.assertFalse(r["physical_limits_verified"])
        self.assertFalse(r["control_commands"])
        self.assertEqual(r["scenario_reserve_candidate_pct"],20)
        self.assertEqual(r["slots"]["2"]["bms"],{})
        self.assertEqual(r["slots"]["1"]["settings"]["p3_0035"]["frame_id"],2)

    def test_low_soc_requires_two_recent_numeric_fc03_percent_records(self):
        devices=[dict(slot_no=i,id=i,device_key=f"deye_inverter_{i}",kind="inverter",
                      model="SUN-20K-SG05LP3-EU-SM2",member_verified=1,transport_verified=1) for i in (1,2)]
        low=dict(field_key="p3_0035",physical_verified=1,age_seconds=599,binding_active=1,binding_fc=3,
                 binding_start=117,binding_count=1,value_text=None,value_decimal=0,unit="%",observed_at_utc=T,
                 evidence_poll_id=1,evidence_frame_id=2,evidence_mapping_revision="a"*64)
        def report(**change):
            with patch.object(web,"parallel_registered_devices",return_value=devices),patch.object(
                    web,"latest_modbus_fields",side_effect=[[low],[dict(low,**change)]]):
                return web.tou_archive_report()["scenario_reserve_candidate_pct"]
        self.assertEqual(report(),0)
        for change in (dict(age_seconds=600),dict(unit="V"),dict(value_decimal=10),dict(binding_start=115),
                       dict(binding_fc=4),dict(binding_active=0),dict(value_text="0"),dict(physical_verified=0)):
            self.assertIsNone(report(**change))
        def slot(value):
            return {"settings":{"p3_0161":dict(value=value,fc=3,words=[592],numeric=True,unit="Ah",age_seconds=89)}}
        pairs=web.battery_setting_pairs({"1":slot("424"),"2":slot("420")})
        self.assertEqual(pairs["p3_0161"]["difference"],4)
        self.assertEqual(pairs["p3_0021"]["state"],"missing")

    def test_tou_missing_and_stale_are_not_applied(self):
        devices=[dict(slot_no=i,id=i,device_key=f"deye_inverter_{i}",kind="inverter",
                      model="SUN-20K-SG05LP3-EU-SM2",member_verified=1,transport_verified=1) for i in (1,2)]
        def records(device_id):
            return [dict(field_key="p3_0035",physical_verified=1,age_seconds=601,
                         value_text=None,value_decimal=20,unit="%",observed_at_utc=T,
                         evidence_poll_id=1,evidence_frame_id=2,evidence_mapping_revision="a"*64),
                    dict(field_key="p3_0065",physical_verified=0,value_text="00FF")]
        with patch.object(web,"parallel_registered_devices",return_value=devices),patch.object(web,"latest_modbus_fields",side_effect=records):
            with web.app.test_request_context("/api/v1/battery/tou-settings"):
                r=battery_routes.battery_tou_settings().get_json()
        self.assertIsNone(r["schedule_values_match"])
        self.assertIsNone(r["scenario_reserve_candidate_pct"])
        self.assertNotIn("p3_0065",r["slots"]["1"]["settings"])


    def test_tou_bms_ambiguous_current_rejected(self):
        base=dict(field_key="p3_0119",physical_verified=1,age_seconds=10,
                  value_text=None,unit="A",observed_at_utc=T,evidence_poll_id=1,
                  evidence_frame_id=2,evidence_mapping_revision="a"*64)
        for val in (None,0,-1,"NaN",1001,-1001,"0.1","bad"):
            self.assertEqual(web.tou_evidence([dict(base,value_decimal=val)],web.TOU_BMS_KEYS),{})
        for val in (-10,10):
            self.assertEqual(web.tou_evidence([dict(base,value_decimal=val)],web.TOU_BMS_KEYS)["p3_0119"]["value"],str(val))
        self.assertEqual(web.tou_evidence([dict(base,value_decimal=10,unit="V")],web.TOU_BMS_KEYS),{})

    def test_clock_compares_at_capture_and_never_claims_permanent_sync(self):
        capture=datetime(2026,12,12,14,11,54)
        base=dict(value="2026-12-12T16:11:54",observed_at_utc=capture,age_seconds=6)
        r=web.tou_clock_observation(base)
        self.assertEqual(r["state"],"matches_kyiv_at_capture")
        self.assertEqual(r["offset_from_kyiv_seconds"],0)
        r=web.tou_clock_observation(dict(base,value="2026-12-12T14:11:54"))
        self.assertEqual(r["state"],"differs_from_kyiv_at_capture")
        self.assertEqual(r["offset_from_kyiv_seconds"],-7200)
        self.assertEqual(web.tou_clock_observation(dict(base,age_seconds=121))["state"],"archived")
        self.assertEqual(web.tou_clock_observation(dict(base,value="2026-12-12T16:11:54+02:00"))["state"],"invalid")
        self.assertEqual(web.tou_clock_observation(None)["state"],"missing")
        summer=dict(base,value="2026-07-12T17:11:54",observed_at_utc=datetime(2026,7,12,14,11,54))
        self.assertEqual(web.tou_clock_observation(summer)["offset_from_kyiv_seconds"],0)


    def test_common_rollup_history_uses_completed_compatible_days(self):
        from standalone.common_load_profile import planning_profile, METHOD
        from standalone.energy_period_rollup import utc_midnight
        cutoff=date(2026,12,12)
        days=[date(2026,12,d) for d in (7,8,9,10,11)]
        records=[]
        for i,day in enumerate(days):
            lo=utc_midnight(day)
            records.append({"date":day.isoformat(),"report":{"last":utc_midnight(day+timedelta(days=1)),
                "load_profile":{"method":METHOD,"hours":[{"start":lo,"mean_kw":i,"peak_5min_kw":i+1}]}}})
        target=utc_midnight(date(2026,12,14))
        out=planning_profile(records,[(target,target+timedelta(hours=1)),(target+timedelta(hours=1),target+timedelta(hours=2))],cutoff,7)
        self.assertEqual(out[0]["history_samples"],5)
        self.assertEqual(out[0]["load_kwh"],2)
        self.assertIsNone(out[1]["load_kwh"])
        weekend=utc_midnight(date(2026,12,13))
        self.assertIsNone(planning_profile(records,[(weekend,weekend+timedelta(hours=1))],cutoff,7)[0]["load_kwh"])
        with self.assertRaises(ValueError):planning_profile(records+[records[0]],[(target,target+timedelta(hours=1))],cutoff,7)

    def test_common_rollup_api_no_counter_fallback(self):
        from standalone import common_load_profile as cp
        q=("/api/v1/battery/night-plan?date=2026-12-10&period=day&method=site-plan-v1"
           "&capacity_kwh=30.72&initial_soc=80&reserve_soc=20&grid_charge_kw=5"
           "&charge_hours=0&battery_charge_limit_kw=5&battery_discharge_limit_kw=5"
           "&start_hour=6&horizon_hours=2&history_days=7&pv_mode=zero&load_history_mode=common_rollup")
        def profile(_db,_devices,buckets,*args):
            return ([{"start":lo,"end":hi,"load_kwh":2 if i==0 else None,"history_samples":3 if i==0 else 0}
                     for i,(lo,hi,*_) in enumerate(buckets)],"a"*64)
        with patch.object(web,"parallel_registered_devices",return_value=[]),patch.object(cp,"read_planning_profile",side_effect=profile),patch.object(ce,"load_estimates") as counter:
            with web.app.test_request_context(q):
                r=battery_routes.battery_night_plan().get_json()
        counter.assert_not_called()
        self.assertEqual(r["counter_scope"],"common_eight_stream_estimate")
        self.assertEqual(r["load_source_signature"],"a"*64)
        self.assertEqual(r["input_coverage"]["history_hours"],1)
        self.assertEqual(r["hours"][0]["load_source"],"common_rollup_history")
        self.assertIsNone(r["hours"][1]["load_kwh"])
        self.assertIsNone(r["summary"])

    def test_tou_reference_wrap_and_missing_never_mutates_plan(self):
        from standalone.battery_planning import compare_tou_reference
        from copy import deepcopy
        fields={}
        for i,h in enumerate((2,7,9,15,18,21)):
            fields[f"p3_{66+i:04d}"]=dict(value=f"{h:02d}:00",age_seconds=200,unit=None)
            fields[f"p3_{84+i:04d}"]=dict(value=str(20+i*10),age_seconds=200,unit="%")
        archive={"schedule_values_match":True,"slots":{s:{"settings":deepcopy(fields)} for s in ("1","2")}}
        hours=fixture([2]*4,[0]*4)
        for i,h in enumerate(hours):
            h["start"]=datetime(2026,12,10,22)+timedelta(hours=i)
            h["end"]=h["start"]+timedelta(hours=1)
            h["end_soc"]=60
        before=deepcopy(hours)
        r=compare_tou_reference(hours,archive)
        self.assertEqual([x["program"] for x in r["rows"]],[6,6,1,1])
        self.assertEqual([x["difference_pp"] for x in r["rows"]],[-10,-10,40,40])
        self.assertEqual(hours,before)
        self.assertFalse(r["applied_to_plan"])
        self.assertFalse(r["grid_availability_verified"])
        for s in ("1","2"):archive["slots"][s]["settings"]["p3_0066"]["value"]="02:30"
        self.assertEqual(compare_tou_reference(hours,archive)["rows"][2]["state"],"boundary_or_dst")
        archive["slots"]["2"]["settings"]["p3_0066"]["age_seconds"]=601
        self.assertEqual(compare_tou_reference(hours,archive)["state"],"missing_or_stale_settings")

    def test_pv_forecast_diagnostics_distinguish_missing_and_outside(self):
        from standalone.battery_planning import forecast_input_diagnostics
        h=fixture([2]*4,[None,0,None,None])
        forecast={"arrays":[{"hours":[{"start_utc":"2026-12-10T01:00:00Z"},{"start_utc":"2026-12-10T02:00:00Z"}]}]}
        r=forecast_input_diagnostics(h,forecast,"available")
        self.assertEqual([x["state"] for x in r["rows"]],["outside_forecast_window","available","missing_paired_prediction","outside_forecast_window"])
        self.assertEqual(forecast_input_diagnostics(h,{},"not_configured")["rows"][0]["state"],"not_configured")

    def test_site_planner_requests_extended_cache_only(self):
        from standalone import pv_forecast as pf
        q=("/api/v1/battery/night-plan?date=2026-12-10&period=day&method=site-plan-v1"
           "&capacity_kwh=30.72&initial_soc=80&reserve_soc=20&grid_charge_kw=5"
           "&charge_hours=0&battery_charge_limit_kw=5&battery_discharge_limit_kw=5"
           "&start_hour=6&horizon_hours=2&history_days=7&pv_mode=cached&hourly_load=0:2,1:2")
        with patch.object(web,"parallel_registered_devices",return_value=[]),patch.object(pf,"peek_forecast",return_value={"state":"not_configured"}) as peek:
            with web.app.test_request_context(q):
                result=battery_routes.battery_night_plan().get_json()
        self.assertTrue(peek.call_args.kwargs["planning"])
        self.assertIsNone(result["summary"])
        self.assertEqual(result["input_coverage"]["missing_pv_hours"],2)
        self.assertEqual(result["forecast_input_diagnostics"]["rows"][0]["state"],"not_configured")

    def test_integrated_ac_dc_ledger_reserve_and_grid_windows(self):
        r=plan(fixture([4,0,12,2],[0,6,1,0]),params(initial_soc=21,charge_hours=0,
            grid_windows=[{"start_hour":1,"end_hour":2,"ac_limit_kw":2}]))
        self.assertTrue(r["summary"]["energy_ledger_verified"])
        self.assertLess(r["summary"]["max_ac_balance_residual_kwh"],1e-8)
        self.assertLess(r["summary"]["max_dc_balance_residual_kwh"],1e-8)
        for h in r["hours"]:
            self.assertEqual(h["soc_reference"],"end_of_interval")
            self.assertEqual(h["unserved_load_kwh"],h["grid_support_kwh"])
        self.assertGreater(r["summary"]["unserved_load_kwh"],0)
if __name__=="__main__":
    unittest.main()
