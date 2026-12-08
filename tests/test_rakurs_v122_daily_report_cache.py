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
from standalone import app as web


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
                for handler,route in ((web.energy_profile,"/api/v1/energy/profile"),(web.energy_balance,"/api/v1/energy/balance")):
                    with web.app.test_request_context(route,query_string={"date":self.key,"period":"day","method":"branch-calendar-v1"}):
                        self.assertEqual(handler().get_json()["state"],"available")
                        self.assertEqual(read.call_args.args[1],"energy")
                with web.app.test_request_context("/api/v1/parallel/inverter-analytics",query_string={"fresh":"1"}):
                    self.assertIsNone(web.materialized_daily_report("inverter",self.day,self.devices))
                self.assertEqual(read.call_count,2)


if __name__=="__main__":
    unittest.main()
