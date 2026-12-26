"""Topology-aware hourly PV projection contract."""
import copy
import json
from pathlib import Path
import sys
import unittest
from datetime import datetime,timezone

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone import pv_profile as pv
from standalone import pv_topology_forecast as f

class TopologyForecastTests(unittest.TestCase):
    def setUp(self):
        self.top=json.loads((ROOT/"deploy/rakurs/standalone/pv_topology.example.json").read_text())
        self.profile=pv.default_profile()
        self.t=int(datetime(2026,6,21,10,tzinfo=timezone.utc).timestamp())
        self.row={"stamp":self.t,"ghi_wh_m2":700.,"bhi_wh_m2":500.,"dhi_wh_m2":200.,"bni_wh_m2":650.,"temperature_c":25.}
    def run_model(self,rows,hi=None):
        return f.model(self.top,self.profile,47.9,33.35,rows,self.t,hi or self.t+3600)
    def test_physical_mapping_and_95_degree_plane(self):
        r=self.run_model([self.row])
        h=r["hours"][0]
        self.assertEqual(r["total_kwp"],23.76)
        self.assertEqual(r["gamma_per_c"],-.0026)
        self.assertEqual(r["orientation_state"],"provisional")
        self.assertEqual([(t["slot"],t["mppt"],t["kwp"]) for t in h["trackers"]],[(1,1,5.28),(1,2,5.28),(2,1,13.2)])
        p={x["plane"]:x for x in h["planes"]}
        self.assertGreater(p[2]["poa_wh_m2"],0)
        self.assertNotEqual(p[1]["poa_wh_m2"],p[2]["poa_wh_m2"])
        self.assertAlmostEqual(h["inverters"][0]["estimated_kwh"],5.28*(p[1]["specific_kwh_kwp"]+p[2]["specific_kwh_kwp"]))
        self.assertAlmostEqual(h["inverters"][1]["estimated_kwh"],13.2*p[1]["specific_kwh_kwp"])
        self.assertAlmostEqual(h["estimated_kwh"],sum(x["estimated_kwh"] for x in p.values()))
        self.assertAlmostEqual(h["estimated_kwh"],sum(x["estimated_kwh"] for x in h["trackers"]))
    def test_missing_not_zero_and_partial_coverage(self):
        r=self.run_model([self.row],self.t+7200)
        self.assertEqual(r["common_hours"],1)
        self.assertFalse(r["complete"])
        self.assertIsNone(r["hours"][1]["estimated_kwh"])
        for key in ("temperature_c","bni_wh_m2"):
            row=dict(self.row);del row[key]
            r=self.run_model([row])
            self.assertIsNone(r["estimated_kwh"])
            self.assertTrue(all(t["estimated_kwh"] is None for t in r["hours"][0]["trackers"]))
    def test_inverter_without_installed_trackers_is_zero_and_does_not_hide_the_system(self):
        top=copy.deepcopy(self.top)
        for tracker in top["trackers"]:
            if tracker["slot"]==2:tracker.update(strings=0,panels_per_string=0,plane=None)
        hour=f.model(top,self.profile,47.9,33.35,[self.row],self.t,self.t+3600)
        h=hour["hours"][0]
        self.assertEqual(h["inverters"][1]["estimated_kwh"],0.0)
        self.assertIsNotNone(h["inverters"][0]["estimated_kwh"])
        self.assertEqual(hour["state"],"available")
        self.assertAlmostEqual(hour["estimated_kwh"],h["inverters"][0]["estimated_kwh"])
        missing=dict(self.row);del missing["temperature_c"]
        gap=f.model(top,self.profile,47.9,33.35,[missing],self.t,self.t+3600)["hours"][0]
        self.assertIsNone(gap["inverters"][0]["estimated_kwh"])
        self.assertIsNone(gap["estimated_kwh"])
        self.assertEqual(gap["inverters"][1]["estimated_kwh"],0.0)
    def test_zero_and_invalid_resource(self):
        zero=dict(self.row,ghi_wh_m2=0,bhi_wh_m2=0,dhi_wh_m2=0,bni_wh_m2=0)
        self.assertEqual(self.run_model([zero])["estimated_kwh"],0)
        for row in (dict(self.row,ghi_wh_m2=20),dict(self.row,bni_wh_m2=float("nan")),dict(self.row,temperature_c=True)):
            self.assertEqual(self.run_model([row])["state"],"unavailable")
        with self.assertRaises(ValueError):self.run_model([self.row,self.row])
    def test_thermal_and_legacy_geometry_independence(self):
        cool=self.run_model([dict(self.row,temperature_c=0)])["estimated_kwh"]
        hot=self.run_model([dict(self.row,temperature_c=40)])["estimated_kwh"]
        self.assertGreater(cool,hot)
        before=self.run_model([self.row])["estimated_kwh"]
        self.profile["gamma_per_c"]=-.01
        self.profile["arrays"][0]["tilt"]=5
        self.assertEqual(before,self.run_model([self.row])["estimated_kwh"])

    def test_provider_hour_end_and_temperature_endpoints(self):
        from standalone import pv_forecast as pf
        raw={"enabled":True,"provider":"open_meteo_noncommercial","terms_accepted":True,
             "external_location_sharing_approved":True,"noncommercial_use_confirmed":True,
             "model_basis":"physical_topology","accept_provisional_orientation":True}
        site={"latitude":47.9,"longitude":33.35}
        now=self.t-3600
        config=pf.topology_config(raw,self.profile,site,self.top)
        self.assertEqual([a["kwp"] for a in config["arrays"]],[10.56,13.2])
        with self.assertRaises(ValueError):
            pf.topology_config(dict(raw,accept_provisional_orientation=False),self.profile,site,self.top)
        self.assertEqual(pf.provisioned_config(raw,self.profile,site,self.top),raw)
        payload={"hourly_units":dict(f.PROVIDER_UNITS),"hourly":{"time":[self.t,self.t+3600,self.t+7200],
                   "shortwave_radiation":[0,700,0],"direct_radiation":[0,500,0],"diffuse_radiation":[0,200,0],
                   "direct_normal_irradiance":[0,650,0],"temperature_2m":[20,30,30]}}
        r=pf.model([payload],config,now)
        self.assertEqual(r["common_hours"],2)
        self.assertAlmostEqual(r["estimated_kwh"],self.run_model([self.row])["estimated_kwh"])
        self.assertEqual(r["arrays"][0]["hours"][0]["start_utc"],f.iso(self.t))
        self.assertIsNone(r["arrays"][0]["hours"][2]["kw"])
        self.assertEqual(r["arrays"][1]["hours"][1]["kw"],0)
        self.assertIsNone(r["arrays"][0]["tilt"])
        self.assertEqual(r["model_basis"],"physical_topology")
        bad=copy.deepcopy(payload);bad["hourly_units"]["direct_radiation"]="kW/m²"
        with self.assertRaises(ValueError):pf.model([bad],config,now)
        bad=copy.deepcopy(payload);bad["hourly"]["temperature_2m"][0]=None
        self.assertIsNone(pf.model([bad],config,now)["arrays"][0]["hours"][0]["kw"])
        import tempfile
        from unittest.mock import Mock,patch
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"forecast.json";fetch=Mock(return_value=payload)
            with patch.object(pf.time,"time",return_value=now):
                first=pf.cached_forecast(config,now,path,fetch)
                self.assertEqual(first["common_hours"],2)
                self.assertEqual(pf.cached_forecast(config,now,path,fetch),first)
                fetch.assert_called_once_with(config,None)
            self.assertNotIn("latitude",path.read_text())
            self.assertNotIn("api_key",path.read_text())
            with patch.object(pf,"load_config",return_value=config):
                self.assertEqual(pf.peek_forecast(now,path)["common_hours"],2)
            with patch.object(pf,"load_config",return_value=config),patch.object(pf.pv_profile,"load",return_value=self.profile),patch.object(pf,"cached_forecast") as fetch:
                self.assertEqual(pf.scheduled_refresh(check=True),{"state":"ready"})
                fetch.assert_not_called()

    def test_planning_uses_exact_complete_inverter_hours(self):
        from standalone import pv_forecast as pf
        h={"start_utc":f.iso(self.t),"end_utc":f.iso(self.t+3600),"kw":2.5}
        next_hour={"start_utc":f.iso(self.t+3600),"end_utc":f.iso(self.t+7200),"kw":0}
        report={"state":"available","arrays":[{"slot":1,"hours":[h,next_hour]},
                {"slot":2,"hours":[dict(h,kw=3),dict(next_hour,kw=0)]}]}
        self.assertEqual(pf.planning_energy(report),{h["start_utc"]:5.5,next_hour["start_utc"]:0})
        bad=copy.deepcopy(report)
        bad["arrays"][1]["hours"][0]["kw"]=None
        self.assertEqual(pf.planning_energy(bad),{next_hour["start_utc"]:0})
        bad=copy.deepcopy(report)
        bad["arrays"][1]["hours"][0]["kw"]=True
        self.assertNotIn(h["start_utc"],pf.planning_energy(bad))
        bad=copy.deepcopy(report)
        bad["arrays"][1]["hours"].append(dict(h))
        self.assertEqual(pf.planning_energy(bad),{})
        bad=copy.deepcopy(report)
        bad["arrays"][0]["hours"][0]["end_utc"]=f.iso(self.t+7200)
        self.assertEqual(pf.planning_energy(bad),{})
        self.assertEqual(pf.planning_energy(dict(report,state="unavailable")),{})
        self.assertEqual(pf.planning_energy({"state":"not_configured"}),{})

    def test_planning_cache_extends_without_changing_public_or_evaluation_view(self):
        from standalone import pv_forecast as pf
        from unittest.mock import patch,Mock
        import tempfile
        config=pf.topology_config({"enabled":True,"provider":"open_meteo_noncommercial",
            "terms_accepted":True,"external_location_sharing_approved":True,
            "noncommercial_use_confirmed":True,"accept_provisional_orientation":True},
            self.profile,{"latitude":47.9,"longitude":33.35},self.top)
        now=self.t-3600
        def payload(n):
            return {"hourly_units":dict(f.PROVIDER_UNITS),"hourly":{
                "time":[now+i*3600 for i in range(n)],
                **{k:[0]*n for k in f.PROVIDER_FIELDS},
                "temperature_2m":[20]*n}}
        with tempfile.TemporaryDirectory() as folder:
            for n,expected in ((74,72),(104,96)):
                path=Path(folder)/str(n);fetch=Mock(return_value=payload(n))
                with patch.object(pf.time,"time",return_value=now):
                    public=pf.cached_forecast(config,now,path,fetch)
                self.assertEqual(public["expected_hours"],48)
                self.assertEqual(public["common_hours"],48)
                before=path.read_bytes()
                with patch.object(pf,"load_config",return_value=config),patch.object(f,"retrieve") as network:
                    extended=pf.peek_forecast(now,path,planning=True)
                    standard=pf.peek_forecast(now,path)
                    aged=pf.peek_forecast(now+6*3600,path,planning=True)
                network.assert_not_called()
                self.assertEqual(path.read_bytes(),before)
                self.assertEqual(standard["expected_hours"],48)
                self.assertEqual(extended["expected_hours"],expected)
                self.assertEqual(extended["common_hours"],expected)
                self.assertEqual(len(pf.planning_energy(extended)),expected)
                self.assertEqual(extended["arrays"][0]["hours"][0]["start_utc"],f.iso(self.t))
                self.assertEqual(extended["arrays"][0]["hours"][:48],standard["arrays"][0]["hours"])
                self.assertEqual(len(pf.planning_energy(aged)),min(96,n-8))
                snapshot=json.loads(before)["history"][0]
                self.assertTrue(all(row[1]<self.t+48*3600 for row in snapshot["rows"]))
                # Midnight + 47 further hours requires no invented values.
                values=pf.planning_energy(extended)
                self.assertEqual(sum(f.iso(self.t+i*3600) in values for i in range(47,95)),48 if n==104 else 25)
                self.assertEqual(pf.planning_energy(dict(extended,planning_lookahead_hours=None)),{})
                fetch.assert_called_once_with(config,None)

    def test_planning_model_does_not_fill_missing_provider_hour_or_tail(self):
        from standalone import pv_forecast as pf
        config=pf.topology_config({"enabled":True,"provider":"open_meteo_noncommercial",
            "terms_accepted":True,"external_location_sharing_approved":True,
            "noncommercial_use_confirmed":True,"accept_provisional_orientation":True},
            self.profile,{"latitude":47.9,"longitude":33.35},self.top)
        stamps=[self.t+i*3600 for i in range(54)]
        payload={"hourly_units":dict(f.PROVIDER_UNITS),"hourly":{"time":stamps,
            **{k:[0]*54 for k in f.PROVIDER_FIELDS},"temperature_2m":[20]*54}}
        payload["hourly"]["temperature_2m"][50]=None
        report=f.provider_model(payload,config,self.t-3600,planning=True)
        values=pf.planning_energy(report)
        self.assertEqual(len(report["hours"]),53)
        self.assertNotIn(f.iso(self.t+49*3600),values)
        self.assertNotIn(f.iso(self.t+50*3600),values)
        self.assertNotIn(f.iso(stamps[-1]),values)
        self.assertEqual(values[f.iso(self.t+51*3600)],0)
        with self.assertRaises(ValueError):
            f.provider_payload({"hourly_units":dict(f.PROVIDER_UNITS),"hourly":{
                "time":[self.t+i*3600 for i in range(f.MAX_PROVIDER_HOURS+1)],
                **{k:[0]*(f.MAX_PROVIDER_HOURS+1) for k in f.PROVIDER_UNITS}}})

    def test_historical_and_forecast_use_identical_physical_kernel(self):
        import sqlite3,tempfile
        from unittest.mock import patch
        from standalone import weather_history as nasa
        site={"latitude":47.9,"longitude":33.35}
        with tempfile.TemporaryDirectory() as folder:
            cams=Path(folder)/"cams.db";temps=Path(folder)/"nasa.db"
            for path in (cams,temps):
                with sqlite3.connect(path) as con:
                    con.execute("CREATE TABLE metadata(key TEXT,value TEXT)")
                    con.execute("INSERT INTO metadata VALUES('site',?)",(nasa.site_identity(site),))
                    if path==cams:
                        con.execute("INSERT INTO metadata VALUES('source','CAMS Radiation Service v4.6')")
                        con.execute("CREATE TABLE solar(stamp INTEGER,ghi_wh_m2 REAL,bhi_wh_m2 REAL,dhi_wh_m2 REAL,bni_wh_m2 REAL,reliability REAL)")
                        con.executemany("INSERT INTO solar VALUES(?,?,?,?,?,?)",[(self.t,700,500,200,650,1),(self.t+3600,0,0,0,0,1),(self.t+7200,0,0,0,0,0)])
                    else:
                        con.execute("CREATE TABLE weather(stamp INTEGER,temperature_c REAL)")
                        con.executemany("INSERT INTO weather VALUES(?,?)",[(self.t,25),(self.t+3600,25),(self.t+7200,25)])
            with patch.object(nasa,"connect_read",side_effect=lambda path:sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)):
                report=f.historical_model(self.top,self.profile,site,self.t,self.t+3*3600,cams_path=cams,nasa_path=temps)
                self.assertEqual(report["method"],f.MODEL)
                self.assertEqual(report["common_hours"],2)
                self.assertIsNone(report["hours"][2]["estimated_kwh"])
                self.assertEqual(report["hours"][1]["estimated_kwh"],0)
                self.assertEqual(report["hours"][0],self.run_model([self.row])["hours"][0])
                self.assertEqual(len(report["tracker_summary"]),3)
                self.assertAlmostEqual(sum(t["estimated_kwh"] for t in report["tracker_summary"]),report["estimated_kwh"])
                for t in report["tracker_summary"]:
                    self.assertEqual(t["coverage_hours"],2)
                    self.assertAlmostEqual(t["specific_kwh_kwp"],t["estimated_kwh"]/t["kwp"])
                self.assertFalse(report["actual_mppt_energy_verified"])
                with self.assertRaises(ValueError):
                    f.historical_model(self.top,self.profile,dict(site,latitude=48),self.t,self.t+3600,cams_path=cams,nasa_path=temps)
        with self.assertRaises(ValueError):
            f.historical_model(self.top,self.profile,site,self.t,self.t+26*3600)

    def test_noaa_accumulation_components_and_pacing(self):
        from standalone import pv_forecast as pf
        from unittest.mock import Mock
        cycle=int(datetime(2026,12,11,tzinfo=timezone.utc).timestamp())
        prev=dict(ghi=(6,9,182.24),vb=(6,9,28.456),vd=(6,9,56.480001953125),nb=(6,9,68.04),nd=(6,9,29.272000976562502))
        cur=dict(ghi=(6,10,187.14),vb=(6,10,21.992),vd=(6,10,67.576),nb=(6,10,52.36),nd=(6,10,45.208))
        self.assertAlmostEqual(f.noaa_hour_energy(prev["ghi"],cur["ghi"],10),201.84)
        ghi,bhi,dhi,dni=f.noaa_components(prev,cur,10,cycle+9*3600,47.9,33.35)
        self.assertAlmostEqual(ghi,201.84)
        self.assertAlmostEqual(bhi,7.92)
        self.assertGreater(dni,bhi)
        self.assertEqual(f.noaa_hour_energy(None,(10,11,30),11),30)
        self.assertIsNone(f.noaa_hour_energy(None,cur["ghi"],10))
        self.assertIsNone(f.noaa_hour_energy((6,9,100),(6,10,10),10))
        self.assertEqual(f.noaa_components({},cur,10,cycle+9*3600,47.9,33.35),(None,)*4)
        raw={"enabled":True,"provider":"noaa_gfs","model_basis":"physical_topology",
             "regional_download_approved":True,"accept_provisional_orientation":True}
        site={"latitude":47.9,"longitude":33.35}
        config=pf.topology_config(raw,self.profile,site,self.top)
        self.assertEqual(pf.provisioned_config(raw,self.profile,site,self.top),raw)
        with self.assertRaises(ValueError):
            pf.provisioned_config(dict(raw,regional_download_approved=False),self.profile,site,self.top)
        with self.assertRaises(ValueError):
            pf.cached_forecast(config,cycle+9*3600)
        pause=Mock()
        def download(lead):
            return {**{k:(lead-1,lead,0.) for k in f.NOAA_FIELDS.values()},"temp":0.}
        payload=f.noaa_retrieve(config,cycle,cycle+9*3600,download=download,sleep=pause)
        self.assertEqual(pause.call_count,len(payload["hourly"]["time"])-1)
        self.assertTrue(all(call.args==(10,) for call in pause.call_args_list))
        now=cycle+9*3600
        result=f.provider_model(payload,config,now,planning=True)
        self.assertEqual(result["common_hours"],96)
        self.assertEqual(result["provider"],"NOAA GFS")
        self.assertEqual(result["estimated_kwh"],0)

if __name__=="__main__":unittest.main()
