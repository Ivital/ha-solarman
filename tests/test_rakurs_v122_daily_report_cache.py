"""V122 cache contract, no external services or actual archive access."""
import json
import sys
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import daily_report_cache as c
from standalone import app as web, grid_load_blueprint as grid_load_routes


class DailyReportCacheTests(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path=Path(d.name)/"daily-reports.json"
        self.day=datetime(2026,10,25)
        self.bounds=web.profile_bounds(self.day,"day")
        self.now=datetime(2026,10,26,12,tzinfo=timezone.utc)
        self.devices=[{"id":1,"slot_no":1,"device_key":"a","serial_number":"A"},
                      {"id":2,"slot_no":2,"device_key":"b","serial_number":"B"}]
        self.key=self.day.date().isoformat()
        self.inverter={"state":"available","start":c.utc(self.bounds[0][0]),"end":c.utc(self.bounds[-1][1]),
                       "frame_count":2,"physical_topology_verified":False,
                       "comparison_physical_simultaneity_verified":False,
                       "inverters":[{"slot":1,"device_key":"a"},{"slot":2,"device_key":"b"}],
                       "aligned_comparisons":{"pv_power":{"mean":"1.000000001"}}}
        self.energy={"state":"available","date":self.key,"period":"day","counter_scope":"branch_gross_sum",
                     "aggregation_verified":False,"physical_scope_verified":False,"errors":[],
                     "buckets":[{"start":c.utc(a),"end":c.utc(b),"value":None} for a,b,*_ in self.bounds]}
        self.assertEqual(len(self.bounds),25)

    def write(self,age=0):
        generated=(self.now-timedelta(seconds=age)).isoformat()
        c.publish(self.path,c.identity(self.devices),{self.key:{
            k:{"generated_utc":generated,"report":v}
            for k,v in (("inverter",self.inverter),("energy",self.energy))}})

    def read(self,kind="inverter",devices=None,now=None):
        return c.read_report(self.path,kind,self.day,self.devices if devices is None else devices,
                             self.bounds,self.now if now is None else now)

    def test_exact_payload_and_dst(self):
        self.write()
        for kind,expected in (("inverter",self.inverter),("energy",self.energy)):
            report=self.read(kind)
            self.assertEqual(report.pop("report_cache")["max_age_seconds"],300)
            self.assertEqual(report,expected)
        self.assertEqual(len(self.read("energy")["buckets"]),25)
        self.assertEqual(self.path.stat().st_mode & 0o777,0o600)

    def test_expired_future_and_wrong_identity(self):
        self.write(301)
        self.assertIsNone(self.read())
        self.write(-1)
        self.assertIsNone(self.read())
        self.write(300)
        self.assertIsNotNone(self.read())
        self.assertIsNone(self.read(devices=[dict(self.devices[0],serial_number="changed"),self.devices[1]]))
        self.assertIsNone(self.read(devices=self.devices[:1]))
        with patch.object(c,"code_signature",return_value="changed"):
            self.assertIsNone(self.read())

    def test_invalid_reports_fall_back(self):
        self.inverter["state"]="sample_limit"
        self.energy["buckets"].pop()
        self.write()
        self.assertIsNone(self.read())
        self.assertIsNone(self.read("energy"))
        self.path.write_text("not-json")
        self.assertIsNone(self.read())

    def test_fresh_bypass_and_shared_energy_endpoint(self):
        with patch.dict(web.app.config,{"TESTING":False}),patch.object(c,"configured_path",return_value=self.path),patch.object(web,"parallel_registered_devices",return_value=self.devices):
            self.write()
            with patch.object(c,"read_report",return_value={"state":"available","report_cache":{}}) as read:
                for handler,route in ((grid_load_routes.energy_profile,"/api/v1/energy/profile"),(grid_load_routes.energy_balance,"/api/v1/energy/balance")):
                    with web.app.test_request_context(route,query_string={"date":self.key,"period":"day","method":"branch-calendar-v1"}):
                        self.assertEqual(handler().get_json()["state"],"available")
                        self.assertEqual(read.call_args.args[1],"energy")
                with web.app.test_request_context("/api/v1/parallel/inverter-analytics",query_string={"fresh":"1"}):
                    self.assertIsNone(web.materialized_daily_report("inverter",self.day,self.devices))
                self.assertEqual(read.call_count,2)



class SiteCounterLedgerTests(unittest.TestCase):
    def test_site_calendar_roundtrip_dst_and_unknown_revision(self):
        from decimal import Decimal as D
        from standalone import counter_estimates as ce
        from standalone.counter_calendar import site_counter_calendar
        day=datetime(2020,10,25)
        bounds=web.profile_bounds(day,"day")
        self.assertEqual(len(bounds),25)
        now=datetime(2020,10,26,12,tzinfo=timezone.utc)
        cutoff=now.replace(tzinfo=None)
        readings={(slot,k):[dict(state="estimated",value=D(slot),covered_seconds=3600) for _ in bounds]
                  for slot in (1,2) for k in ce.SITE_COUNTERS}
        readings[2,"generator_energy_total"][0]=dict(state="missing",value=None,covered_seconds=0)
        with tempfile.TemporaryDirectory() as work:
            path=Path(work)/"daily-reports.json"
            self.assertTrue(c.publish_site_day(path,day.date(),bounds,"signature",cutoff,readings,{}))
            self.assertIsNone(c.read_site_day(path,day.date(),bounds,"changed",now))
            direct=site_counter_calendar(bounds,cutoff,readings,{})
            for period in ("month","year"):
                report=c.site_calendar_profile(path,day,period,web.profile_bounds(day,period),
                                               web.profile_bounds,"signature",now)
                for scope in ("master_only","branch_sum"):
                    rows=[r for r in report["scenarios"][scope]["hours"] if r["local_key"].startswith(day.date().isoformat())]
                    self.assertEqual(rows,direct["scenarios"][scope]["hours"])
                    self.assertEqual(report["scenarios"][scope]["summary"]["matched_hours"],
                                     25 if scope=="master_only" else 24)
                self.assertEqual(report["report_cache"]["materialized_days"],[day.date().isoformat()])
                self.assertTrue(report["report_cache"]["missing_days"])
                self.assertFalse(report["aggregation_verified"])
            self.assertFalse(c.publish_site_day(path,day.date(),bounds,"signature",cutoff,readings,{(1,"pv_energy_total"):"sample_limit"}))
            with patch.object(c,"site_ledger_code",return_value="changed"):
                self.assertIsNone(c.read_site_day(path,day.date(),bounds,"signature",now))

    def test_current_day_staleness_and_future_values(self):
        from decimal import Decimal as D
        from standalone import counter_estimates as ce
        day=datetime(2020,10,25)
        bounds=web.profile_bounds(day,"day")
        cutoff=bounds[0][0]+timedelta(hours=2)
        now=cutoff.replace(tzinfo=timezone.utc)
        readings={(slot,k):[dict(state="estimated",value=D(1),covered_seconds=3600)
                    if hi<=cutoff else dict(state="future",value=None,covered_seconds=0)
                    for lo,hi,*_ in bounds] for slot in (1,2) for k in ce.SITE_COUNTERS}
        with tempfile.TemporaryDirectory() as work:
            path=Path(work)/"daily-reports.json"
            self.assertTrue(c.publish_site_day(path,day.date(),bounds,"s",cutoff,readings,{}))
            self.assertIsNotNone(c.read_site_day(path,day.date(),bounds,"s",now))
            self.assertIsNone(c.read_site_day(path,day.date(),bounds,"s",now+timedelta(seconds=301)))
            readings[1,"pv_energy_total"][2]=dict(state="estimated",value=D(1),covered_seconds=3600)
            with self.assertRaises(ValueError):
                c.publish_site_day(path,day.date(),bounds,"s",cutoff,readings,{})

    def test_period_api_uses_cache_without_raw_scan(self):
        from standalone import counter_estimates as ce
        devices=[dict(id=i,slot_no=i,modbus_address=i,kind="inverter",member_verified=1,
                      transport_verified=1,serial_number=f"serial{i}",device_key=f"device{i}") for i in (1,2)]
        now=datetime(2020,10,26,12,tzinfo=timezone.utc)
        with patch.object(web,"parallel_registered_devices",return_value=devices), \
             patch.object(c,"configured_path",return_value=Path("/unused")), \
             patch.object(c,"site_ledger_signature",return_value=("s",now)), \
             patch.object(c,"site_calendar_profile",return_value={"source":"materialized_verified_site_counter_ledger"}) as cached, \
             patch.object(ce,"load_estimates",side_effect=AssertionError("raw scan")):
            for period in ("month","year"):
                with web.app.test_request_context("/api/v1/energy/balance",query_string={
                    "period":period,"date":"2020-10-25","method":"site-counter-v1"}):
                    self.assertEqual(grid_load_routes.energy_balance().get_json()["source"],"materialized_verified_site_counter_ledger")
            self.assertEqual(cached.call_count,2)

if __name__=="__main__":
    unittest.main()
