"""V166 #39/#45: field-specific publication horizon and missing rows."""
import sys
import unittest
import sqlite3
import tempfile
from pathlib import Path
from datetime import date
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import weather_status as w,weather_history as n

class FieldTargetsTests(unittest.TestCase):
    def test_meteorology_target_and_recent_days_without_solar_fabrication(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"weather.sqlite"
            with sqlite3.connect(p) as c:
                c.execute("CREATE TABLE weather(stamp INTEGER PRIMARY KEY, temperature_c REAL, ghi_wh_m2 REAL)")
                lo=n.utc_day_start(date(2026,12,4))
                c.executemany("INSERT INTO weather VALUES(?,?,?)",[(lo+i*3600,2,100 if i<24 else None) for i in range(144)])
            with patch.object(n,"connect_read",side_effect=lambda path:sqlite3.connect(path)):
                r=w.archive_status(p,"weather",("temperature_c","ghi_wh_m2"),date(2026,12,4),field_targets={"temperature_c":date(2026,12,9)})
            self.assertEqual(r["fields"][0]["target_extension_days"],5)
            self.assertEqual(r["fields"][0]["hours_behind_target"],0)
            self.assertEqual(r["fields"][1]["target_extension_days"],0)
            self.assertEqual(r["fields"][1]["hours_behind_target"],0)
            self.assertEqual(len(r["days"]),90)
            self.assertEqual(r["days"][-1]["date"],"2026-12-04")
            self.assertEqual(r["days"][-1]["fields"]["ghi_wh_m2"],24)
            recent=r["recent_meteorology_days"]
            self.assertEqual(len(recent),5)
            self.assertEqual(recent[0]["date"],"2026-12-05")
            self.assertEqual(recent[-1]["date"],"2026-12-09")
            self.assertEqual(recent[-1]["fields"]["ghi_wh_m2"],0)
            self.assertEqual(recent[-1]["expected_fields"],["temperature_c"])
            self.assertEqual(recent[-1]["fields"]["temperature_c"],24)
            self.assertEqual(r["state"],"partial")
            self.assertEqual(r["freshness_state"],"current")
            self.assertEqual(r["target_coverage_state"],"partial")
            self.assertEqual(r["fields"][0]["target_window"]["available_hours"],144)
            self.assertEqual(r["fields"][1]["target_window"]["available_hours"],24)
            self.assertEqual(r["fields"][0]["target_window"]["missing_hours"],2160-144)
            self.assertEqual(r["fields"][1]["target_window"]["missing_hours"],2160-24)
            self.assertEqual(r["fields"][0]["target_window"]["end_exclusive_utc"],"2026-12-10T00:00:00Z")
            self.assertEqual(r["fields"][1]["target_window"]["end_exclusive_utc"],"2026-12-05T00:00:00Z")
class SolarSourceAndDaylightTests(unittest.TestCase):
    def test_daylight_keeps_zero_prediction_and_excludes_night(self):
        from datetime import datetime,timezone,timedelta
        from standalone import app as web
        lo=datetime(2026,12,12,10)
        night=lo.replace(hour=0)
        buckets=[(t,t+timedelta(hours=1),"","") for t in (night,lo)]
        predictions={(slot,int(t.replace(tzinfo=timezone.utc).timestamp())):{"issued_at":1,"forecast_kwh":0}
                     for slot in (1,2) for t in (night,lo)}
        arrays=[{"pairs":[{"start":t,"archive_kwh":1 if t==lo else 0,"forecast_kwh":0,
                           "issued_at_utc":"2026-12-11T12:00:00Z","max_gap_seconds":15}
                          for t in (night,lo)]} for _ in (1,2)]
        devices=[dict(id=s,slot_no=s,device_key=f"deye_inverter_{s}",member_verified=1,transport_verified=1) for s in (1,2)]
        r=web.pv_site_accuracy(arrays,buckets,devices,predictions,lo.replace(tzinfo=timezone.utc).timestamp()+7200,{},(47.9,33.35))
        self.assertEqual(r["matched_hours"],2)
        self.assertEqual(r["daylight"]["matched_hours"],1)
        self.assertEqual(r["daylight"]["forecast_kwh"],0)
        self.assertEqual(r["daylight"]["archive_kwh"],2)
        self.assertEqual(r["daylight"]["wape_pct"],100)
        self.assertEqual(r["mae_kwh"],1)
        self.assertEqual(r["daylight"]["mae_kwh"],2)
        self.assertEqual(r["daylight"]["excluded"],{})
        r=web.pv_site_accuracy(arrays,buckets,devices,{},lo.replace(tzinfo=timezone.utc).timestamp()+7200,{},(47.9,33.35))
        self.assertEqual(r["daylight"]["excluded"],{"missing_pair_forecast":1})
        self.assertEqual(r["daylight"]["matched_hours"],0)
        self.assertIsNone(r["daylight"]["mae_kwh"])

    def test_source_status_exposes_only_readonly_cache_summary(self):
        from standalone import app as web,pv_forecast as pv
        with web.app.test_request_context("/api/v1/weather/status"):
            with patch.object(w,"report",return_value={}),patch.object(pv,"forecast_readiness",return_value={}),patch.object(pv,"peek_forecast",return_value={"state":"available","common_hours":48,"provider":"Open-Meteo","payloads":["private"]}),patch.object(pv,"load_config",return_value={"provider":"open_meteo_customer","api_key":"secret"}),patch.object(pv,"forecast") as fetch:
                r=web.weather_source_status().get_json()
        self.assertEqual(r["pv_forecast"]["common_hours"],48)
        self.assertFalse(r["pv_forecast"]["provider_requests"])
        self.assertNotIn("payloads",r["pv_forecast"])
        self.assertNotIn("secret",str(r))
        fetch.assert_not_called()

    def test_calendar_future_and_missing_not_zero(self):
        from datetime import datetime
        from standalone import app as web,pv_profile as pv
        devices=[dict(id=s,slot_no=s) for s in (1,2)]
        with web.app.test_request_context("/api/v1/solar/calendar?month=2099-12"):
            with patch.object(web,"parallel_registered_devices",return_value=devices),patch.object(web,"rows",return_value=[]) as query,patch.object(pv,"load",return_value=None),patch.object(pv,"load_topology",return_value=None):
                r=web.solar_calendar().get_json()
        self.assertEqual(r["days"],{})
        self.assertEqual(len(r["coverage"]),31)
        self.assertEqual(r["coverage"]["2099-12-01"]["state"],"future")
        self.assertEqual(r["coverage"]["2099-12-01"]["completed_hours"],0)
        self.assertIn("m.observed_at_utc <= %s",query.call_args.args[0])

if __name__=="__main__":unittest.main()
