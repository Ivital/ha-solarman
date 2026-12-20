"""CAMS strict source/interval validation and source-preserving fallback tests."""
from datetime import date
from pathlib import Path
import sys
import tempfile
import sqlite3
from unittest.mock import patch
from types import SimpleNamespace
import os
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import solar_resource as m
from standalone import weather_history as n

cfg={"latitude":47.899333,"longitude":33.357694}
raw=("""# File format version: 2
# Title: CAMS Radiation Service v4.6 all-sky irradiation (derived from satellite data).
# Latitude (positive North, ISO 19115): 47.8993
# Longitude (positive East, ISO 19115): 33.3577
# Altitude (m): 74.00
# Time reference: Universal time (UT)
# Summarization (integration) period: 0 year 0 month 0 day 1 h 0 min 0 s
# uom:"Wh m-2" [unit]
# Date begin (ISO 8601): 2025-01-01T00:00:00.0
# Date end (ISO 8601): 2025-01-01T02:00:00.0
# """+m.HEADER+"""
2025-01-01T00:00:00.0/2025-01-01T01:00:00.0;0;0;0;0;0;0;0;0;0;1
2025-01-01T01:00:00.0/2025-01-01T02:00:00.0;300;200;150;50;300;100;70;30;200;0.8
""").encode()
rows,meta=m.parse_csv(raw,cfg)
assert len(rows)==2 and rows[-1][-1]==.8
for bad in [raw.replace(b"47.8993",b"33.3577"),raw.replace(b"Universal time (UT)",b"LST"),raw.replace(b";100;70;30;",b";101;70;30;"),raw.replace(b";0.8",b";nan"),raw.replace(b"2025-01-01T02:00:00.0;300",b"2025-01-01T03:00:00.0;300")]:
    try:m.parse_csv(bad,cfg)
    except ValueError:pass
    else:raise AssertionError("invalid CAMS accepted")
lo=rows[0][0]
c={r[0]:dict(zip(("stamp",*m.COLS),r)) for r in rows}
a=m.aggregate(lo,lo+7200,{lo:{"stamp":lo,"ghi_wh_m2":0,"clear_wh_m2":0},lo+3600:{"stamp":lo+3600,"ghi_wh_m2":None,"clear_wh_m2":100}},c)
assert a["selected"]["source_hours"]=={"nasa":1,"cams":1}
assert a["selected"]["ghi_wh_m2"]==100 and a["selected"]["clear_wh_m2"]==200
assert a["overlap"]["hours"]==1 and a["overlap"]["cams_minus_nasa_pct"] is None
assert a["cams"]["reliability_below_one"]==1
assert m.aggregate(lo,lo+10800,{},c)["selected"]["ghi_wh_m2"] is None
with tempfile.TemporaryDirectory() as directory:
    path=Path(directory)/"cams.sqlite3"
    with patch.object(n,"connect_read",side_effect=lambda p: (p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"):
        m.publish(rows,meta,path)
        result=m.report(date(2025,1,1),"day",path,Path(directory)/"absent.sqlite3")
        assert result["summary"]["cams"]["hours"]==2
        assert result["summary"]["selected"]["source_hours"]=={"nasa":0,"cams":2}
        try:m.publish(rows[1:],meta,path)
        except ValueError:pass
        else:raise AssertionError("destructive replacement")
print("RAKURS_CAMS_VALIDATION_SEPARATE_ARCHIVE_EXACT_FALLBACK=PASS")

# V57 geometry and bounded scenario parameters.
params=m.scenario_parameters({})
assert all(a["kwp"] is None for a in params["arrays"])
for args in [{"tilt1":"nan"},{"azimuth2":"361"},{"kwp1":"-1"},{"albedo":"1.01"},{"pr2":"0"}]:
    try:m.scenario_parameters(args)
    except ValueError:pass
    else:raise AssertionError("bad scenario accepted")
row={"ghi_wh_m2":600,"bhi_wh_m2":400,"dhi_wh_m2":200,"bni_wh_m2":800}
vectors=[(0,-.866025403784,.5)]*12
flat=m.poa(row,vectors,{"tilt":0,"azimuth":180,"kwp":None,"pr":.8},.2)
assert flat["poa_wh_m2"]==600 and flat["scenario_kwh"] is None
south=m.poa(row,vectors,{"tilt":60,"azimuth":180,"kwp":10,"pr":.8},.2)
north=m.poa(row,vectors,{"tilt":60,"azimuth":0,"kwp":10,"pr":.8},.2)
assert abs(south["beam_wh_m2"]-800)<.001 and north["beam_wh_m2"]==0
assert south["poa_wh_m2"]>north["poa_wh_m2"]
assert abs(south["scenario_kwh"]-south["poa_wh_m2"]*.008)<1e-8
assert m.poa(row,[(0,0,-1)],{"tilt":60,"azimuth":220,"kwp":None,"pr":.8},.2) is None
assert m.poa_summary([flat],2)["poa_wh_m2"] is None
assert m.poa_summary([flat],2)["available_values"]["poa_wh_m2"]==600
v=m.sun_vector(m.stamp("2025-06-21T12:00:00"),47.899333,33.357694)
assert abs(sum(x*x for x in v)-1)<1e-9 and v[2]>0
print("RAKURS_POA_SCENARIO_GEOMETRY_COVERAGE=PASS")


# V58: exact shared coverage, no fictitious installed capacity, optional clipping.
opt=m.optimization_parameters({})
assert len(m.OPTIMIZER_TILTS)==19
assert m.optimization_bounds(date(2025,1,1),"season")==m.optimization_bounds(date(2024,12,1),"season")
for bad in ({"ac1":"20"},{"thermal":"yes"},{"noct":"nan"},{"gamma":"1"}):
    try:m.optimization_parameters(bad)
    except ValueError:pass
    else:raise AssertionError("invalid optimizer parameters")
clipped=m.optimization_parameters({"kwp1":"10","ac1":"5","thermal":"1"})
assert m.optimization_yield(1000,clipped["arrays"][0],clipped,25)==.5
assert m.optimization_yield(1000,opt["arrays"][0],opt)==.8
with tempfile.TemporaryDirectory() as directory:
    p=Path(directory)/"cams.sqlite3"
    with patch.object(n,"connect_read",side_effect=lambda p: (p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"):
        m.publish(rows,meta,p)
        with patch.object(m,"sun_vector",return_value=(0,-.866025403784,.5)):
            r=m.optimization_report(date(2025,1,1),"month",opt,p)
        assert r["hours"]==2 and not r["complete"]
        assert all(len(a["candidates"])==19 and a["best_tilts"] and all(c["scenario_kwh"] is None for c in a["candidates"]) for a in r["arrays"])
        with patch.object(m,"sun_vector",return_value=(0,0,-1)):
            r=m.optimization_report(date(2025,1,1),"month",opt,p)
        assert r["hours"]==1 and all(not a["best_tilts"] for a in r["arrays"])
        r=m.optimization_report(date(2025,1,1),"month",m.optimization_parameters({"thermal":"1"}),p,Path(directory)/"absent.sqlite3")
        assert r["state"]=="no_data" and r["hours"]==0
print("RAKURS_V58_MATCHED_TILT_OPTIMIZATION_AND_THERMAL_CLIPPING=PASS")


# V59: exact cyclic monthly schedules and boundaries, deterministic on ties.
grids=[]
for i in range(12):
    target=60 if i in (0,1,10,11) else 15
    grids.append({t:100. if t==target else 0. for t in m.OPTIMIZER_TILTS})
fixed=m.cyclic_tilt_schedule(grids,0)
twice=m.cyclic_tilt_schedule(grids,2)
four=m.cyclic_tilt_schedule(grids,4)
assert fixed["specific_kwh_kwp"]==800 and fixed["changes"]==0
assert twice["specific_kwh_kwp"]==1200 and twice["changes"]==2
assert twice["change_months"]==[3,11]
assert four["specific_kwh_kwp"]==1200 and four["changes"]==2
flat=[{t:1. for t in m.OPTIMIZER_TILTS} for _ in range(12)]
assert m.cyclic_tilt_schedule(flat,4)["tilts"]==[0]*12
with tempfile.TemporaryDirectory() as directory:
    p=Path(directory)/"cams.sqlite3"
    with patch.object(n,"connect_read",side_effect=lambda p: (p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"):
        m.publish(rows,meta,p)
        with patch.object(m,"sun_vector",return_value=(0,-.866025403784,.5)):
            annual=m.optimization_report(date(2025,1,1),"year",opt,p)
        assert len(annual["monthly"])==12
        assert sum(x["hours"] for x in annual["monthly"])==annual["hours"]==2
        assert annual["monthly"][1]["arrays"][0]["candidates"][0]["specific_kwh_kwp"] is None
        assert annual["strategies"]==[]
print("RAKURS_V59_CYCLIC_MONTHLY_TILT_STRATEGIES_AND_MISSING_MONTH_GUARD=PASS")

# V59: segment repair preserves complete vectors, metadata and archive coverage.
with tempfile.TemporaryDirectory() as directory:
    path=Path(directory)/"cams.sqlite3"
    with patch.object(n,"connect_read",side_effect=lambda p: (p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"):
        m.publish(rows,meta,path)
        newer=(rows[1][0],*rows[1][1:-1],.9)
        nextrow=(rows[1][0]+3600,*rows[1][1:])
        assert m.merge_archive([newer,nextrow],meta,path)=={"added":1,"improved":1,"preserved":0}
        before=path.read_bytes()
        assert m.merge_archive(rows,meta,path)=={"added":0,"improved":0,"preserved":2}
        assert path.read_bytes()==before
        for segment,metadata in (([nextrow],dict(meta,altitude_m="1000")),([(nextrow[0]+7200,*nextrow[1:])],meta),([nextrow],dict(meta,site="[0,0]"))):
            try:m.merge_archive(segment,metadata,path)
            except ValueError:pass
            else:raise AssertionError("invalid merge accepted")
            assert path.read_bytes()==before
        con=sqlite3.connect(path)
        assert con.execute("SELECT count(*),max(reliability) FROM solar").fetchone()==(3,1.)
        assert con.execute("SELECT reliability FROM solar WHERE stamp=?",(newer[0],)).fetchone()==(.9,)
        md=dict(con.execute("SELECT key,value FROM metadata"))
        assert md["last_segment_sha256"]==meta["sha256"] and "sha256" not in md
        assert md["archive_rows"]=="3"
        con.close()
assert m.refresh_window(date(2026,11,30),n.utc_day_start(date(2026,11,28)))==(date(2026,11,22),date(2026,11,29))
assert m.refresh_window(date(2026,11,30))==(date(2024,12,31),date(2025,1,30))
print("RAKURS_V59_CAMS_NON_DESTRUCTIVE_SEGMENT_MERGE=PASS")

# V59 comparison uses identical UTC calendar keys, including real zero,
# excluding the leap day and any missing/unreliable paired observations.
with tempfile.TemporaryDirectory() as directory:
    p=Path(directory)/"cams.sqlite3"
    r0,r1=rows
    def shifted(row,year):
        stamp=m.stamp(f"{year}-01-01T{int((row[0]-r0[0])/3600):02}:00:00")
        return (stamp,*row[1:])
    with patch.object(n,"connect_read",side_effect=lambda p: (p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"):
        m.publish([r0,r1,shifted(r0,2026),shifted(r1,2026), (m.stamp("2026-01-01T02:00:00"),*r1[1:])],meta,p)
        with patch.object(m,"sun_vector",return_value=(0,-.866025403784,.5)):
            cmp=m.matched_year_report(2025,2026,opt,p)
        assert cmp["summary"]["hours"]==2 and cmp["summary"]["expected_hours"]==8760
        assert cmp["summary"]["ghi_wh_m2"]==[100.,100.]
        assert all(a["delta_pct"]==0 and a["values"][0]["scenario_kwh"] is None for a in cmp["summary"]["arrays"])
        assert cmp["monthly"][0]["hours"]==2 and cmp["monthly"][1]["arrays"][0]["values"][0]["specific_kwh_kwp"] is None
        assert m.matched_year_report(2025,2027,opt,p)["state"]=="no_data"
        assert m.matched_year_report(2025,2026,clipped,p,Path(directory)/"absent")["state"]=="no_data"
print("RAKURS_V59_MATCHED_UTC_YEAR_COMPARISON=PASS")

# V59 optimized geometry must match the original scalar POA, including
# horizontal, zero DNI, diffuse-only, night and horizon-disagreement cases.
import math
import random
rng=random.Random(59)
for _ in range(100):
    vectors=[m.sun_vector(m.stamp("2025-06-21T00:00:00")+rng.randrange(86400),47.899333,33.357694) for i in range(12)]
    daylight=[v for v in vectors if v[2]>0]
    sample={"ghi_wh_m2":rng.random()*900,"bhi_wh_m2":rng.random()*500,
            "dhi_wh_m2":rng.random()*300,"bni_wh_m2":rng.choice([0.,rng.random()*900])}
    for tilt in (0,5,30,60,90,37.5):
        for azimuth in (0,90,180,220,360):
            a={"tilt":tilt,"azimuth":azimuth,"kwp":None,"pr":.8}
            ref=m.poa(sample,vectors,a,.2)
            fast=m.prepared_poa(sample,daylight,m.prepared_geometry(tilt,azimuth),.2)
            if ref is None:
                assert fast is None
            else:
                assert math.isclose(fast,ref["poa_wh_m2"],rel_tol=1e-13,abs_tol=1e-10)
assert m.prepared_poa(row,[],m.prepared_geometry(60,220),.2) is None
assert m.prepared_poa(dict(row,bni_wh_m2=0),[],m.prepared_geometry(60,220),.2) is not None
with tempfile.TemporaryDirectory() as directory:
    p=Path(directory)/"cams.sqlite3"
    with patch.object(n,"connect_read",side_effect=lambda p: (p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"):
        m.publish(rows,meta,p)
        with patch.object(m,"sun_vector",return_value=(0,-.866025403784,.5)) as solar,patch.object(m,"prepared_poa",wraps=m.prepared_poa) as compute:
            same_opt=dict(opt,arrays=[dict(opt["arrays"][0],tilt=60,azimuth=198),dict(opt["arrays"][0],slot=2,tilt=60,azimuth=198)])
            report=m.optimization_report(date(2025,1,1),"month",same_opt,p)
            assert solar.call_count==12 # zero-DNI first hour does not need vectors
            assert compute.call_count==38 # 19 identical planes, two hours, not 76
            assert report["arrays"][0]["candidates"]==report["arrays"][1]["candidates"]
print("RAKURS_V59_PREPARED_POA_EQUIVALENCE_AND_SHARED_GEOMETRY=PASS")

# V60 CAMS: network-free exact request and complete extent guard.
from standalone import cams_refresh as refresh
from datetime import timedelta
start=date(2025,1,1)
assert refresh.request_for(cfg,start,start,74.)=={
    "sky_type":"observed_cloud","location":{"longitude":cfg["longitude"],"latitude":cfg["latitude"]},
    "altitude":["74.0"],"date":["2025-01-01/2025-01-01"],"time_step":"1hour",
    "time_reference":"universal_time","format":"csv"}
try:refresh.validate_segment(raw,cfg,start,start,74.)
except ValueError:pass
else:raise AssertionError("two-hour CSV cannot satisfy a full-day request")
with tempfile.TemporaryDirectory() as directory:
    p=Path(directory)/"cams.sqlite3"
    with patch.object(n,"connect_read",side_effect=lambda p: (p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"):
        m.publish(rows,meta,p)
        before=p.read_bytes()
        assert refresh.archive_plan(cfg,date(2025,1,2),p,repair_day=date(2024,12,31))==(date(2024,12,31),date(2024,12,31),74.)
        try:refresh.archive_plan(cfg,date(2025,1,2),p,repair_day=date(2025,1,2))
        except ValueError:pass
        else:raise AssertionError("Future/unpublished repair accepted")
        assert p.read_bytes()==before
        from unittest.mock import Mock
        client=Mock()
        client.retrieve.side_effect=lambda dataset,request,target:Path(target).write_bytes(raw)
        factory=Mock(return_value=client)
        try:refresh.refresh(cfg,"test-token",date(2025,1,2),p,factory)
        except ValueError:pass
        else:raise AssertionError("invalid ADS interval accepted")
        assert p.read_bytes()==before
        assert factory.call_count==client.retrieve.call_count==1
        assert client.retrieve.call_args.args[0]==refresh.DATASET
        try:refresh.refresh(cfg,"test-token",date(2025,1,2),p,factory,repair_day=date(2024,12,31))
        except ValueError:pass
        else:raise AssertionError("incomplete historical repair accepted")
        assert client.retrieve.call_args.args[1]["date"]==["2024-12-31/2024-12-31"]
        assert p.read_bytes()==before
        client.retrieve.side_effect=OSError("simulated network failure")
        try:refresh.refresh(cfg,"test-token",date(2025,1,2),p,factory)
        except OSError:pass
        else:raise AssertionError("network failure not raised")
        assert p.read_bytes()==before
print("RAKURS_CAMS_ADS_REQUEST_AND_FAILURE_PRESERVES_ARCHIVE=PASS")

# V61 common-hour multiyear optimization: no annual claim from absent months.
with tempfile.TemporaryDirectory() as folder:
    p=Path(folder)/"cams.sqlite3"
    sample=[*rows,(m.stamp("2026-01-01T00:00:00"),*rows[0][1:]),(m.stamp("2026-01-01T01:00:00"),*rows[1][1:])]
    with patch.object(n,"connect_read",side_effect=lambda p:(p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"),patch.object(m,"sun_vector",return_value=(0,-.866025403784,.5)):
        m.publish(sample,meta,p)
        result=m.multiyear_optimization([2025,2026],opt,p)
        assert result["hours"]==2 and result["state"]=="available"
        assert not result["annual_eligible"] and not result["complete"]
        assert all(not a["plans"] and not a["best_tilts"] for a in result["arrays"])
        assert result["monthly"][0]["hours"]==2 and result["monthly"][11]["hours"]==0
        assert m.multiyear_optimization([2025,2026,2027],opt,p)["state"]=="no_data"
        assert m.multiyear_optimization([2025,2026],clipped,p,Path(folder)/"absent")["state"]=="no_data"
        for bad in ([2025],[2025,2025],[2026,2025],[2025,2026,2027,2028]):
            try:m.multiyear_optimization(bad,opt,p)
            except ValueError:pass
            else:raise AssertionError("invalid years")
print("RAKURS_V61_MULTIYEAR_MATCHED_COVERAGE=PASS")

# Two complete synthetic UTC years with constant diffuse energy: horizontal
# must win, plans must equal the mean of independently scored years.
with tempfile.TemporaryDirectory() as folder:
    p=Path(folder)/"cams.sqlite3"
    sample=[]
    for year,ghi in ((2025,100.),(2026,200.)):
        start=m.stamp(f"{year}-01-01T00:00:00")
        sample.extend((start+i*3600,0.,ghi,0.,ghi,0.,ghi,0.,ghi,0.,1.) for i in range(8760))
    with patch.object(n,"connect_read",side_effect=lambda p:(p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"):
        m.publish(sample,meta,p)
        r=m.multiyear_optimization([2025,2026],opt,p)
        assert r["hours"]==8760 and r["annual_eligible"] and r["complete"]
        for a in r["arrays"]:
            assert a["best_tilts"]==[0]
            assert [p["max_changes"] for p in a["plans"]]==[0,2,4,12]
            for plan in a["plans"]:
                assert plan["changes"]==0 and plan["tilts"]==[0]*12
                assert math.isclose(plan["specific_kwh_kwp"],sum(x["specific_kwh_kwp"] for x in plan["year_values"])/2,abs_tol=1e-6)
print("RAKURS_V61_MULTIYEAR_COMPLETE_AND_EQUAL_YEAR_WEIGHTS=PASS")

# V61 root-provisioned profile: no silent capacity, explicit overrides.
from standalone import pv_profile as profile
from standalone import pv_forecast as pvforecast
import json
p=profile.default_profile()
assert all(a["kwp"] is None and a["ac_limit_kw"] is None for a in p["arrays"])
p["arrays"][0].update(kwp=12.,ac_limit_kw=10.,confirmed=["kwp","ac_limit_kw","azimuth"])
p["arrays"][1].update(tilt=35.,confirmed=["tilt"])
p["noct_c"]=48.
valid=profile.validate(p)
assert valid["arrays"][0]["kwp"]==12. and valid["arrays"][1]["kwp"] is None
with patch.object(profile,"load",return_value=valid):
    args=profile.arguments({"tilt1":"30","kwp1":""})
    assert args["tilt1"]=="30" and args["tilt2"]==35 and args["ac1"] is None
    assert m.optimization_parameters(args)["noct_c"]==48.
    assert profile.public_profile()["state"]=="configured"
with patch.object(profile,"load",return_value=None):
    assert profile.public_profile()["state"]=="scenario_defaults"
    assert profile.arguments({"tilt1":"50"})=={"tilt1":"50"}
bad=json.loads(json.dumps(p));bad["arrays"][0]["confirmed"]=[]
try:profile.validate(bad)
except ValueError:pass
else:raise AssertionError("unconfirmed capacity accepted")
bad=json.loads(json.dumps(p));bad["arrays"][1]["api_key"]="never store"
try:profile.validate(bad)
except ValueError:pass
else:raise AssertionError("unknown key accepted")
print("RAKURS_V61_PV_PROFILE_PROVENANCE_AND_EXPLICIT_OVERRIDES=PASS")

# V62: fixed-geometry hourly model preserves exact resource hours and unknown capacity.
with tempfile.TemporaryDirectory() as folder:
    p=Path(folder)/"cams.sqlite3"
    with patch.object(n,"connect_read",side_effect=lambda p:(p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"),patch.object(m,"sun_vector",return_value=(0,-.866025403784,.5)):
        m.publish(rows,meta,p)
        lo=rows[0][0];hi=lo+3600
        result=m.hourly_potential(lo,hi,opt,p)
        assert set(result)=={lo}
        assert set(result[lo])=={1,2}
        assert all(v["scenario_kwh"] is None for v in result[lo].values())
        assert m.hourly_potential(lo,hi,clipped,p,Path(folder)/"absent")=={}
print("RAKURS_V62_HOURLY_PV_RESOURCE=PASS")

# V78: estimated capacity is independent of confirmed hardware and forecast.
estimate={"version":1,"arrays":[{"slot":1,"panel_count":28,"module_wp":700},{"slot":2,"panel_count":8,"module_wp":700}]}
v=profile.validate_scenario(estimate)
with patch.object(profile,"load",return_value=profile.default_profile()),patch.object(profile,"load_scenario",return_value=v):
    r=profile.public_profile()
    assert r["scenario"]["state"]=="estimated"
    assert [a["kwp"] for a in r["scenario"]["arrays"]]==[19.6,5.6]
    assert r["parameters"]["kwp1"] is None and r["parameters"]["kwp2"] is None
    assert profile.arguments({})["kwp1"] is None
    assert not pvforecast.forecast_readiness()["ready_to_configure"]
    assert profile.arguments({"kwp1":"19.6"})["kwp1"]=="19.6"
for bad in ({"version":True,"arrays":estimate["arrays"]},{"version":1,"arrays":[{"slot":1,"panel_count":True,"module_wp":700},estimate["arrays"][1]]},{"version":1,"arrays":[{"slot":1,"panel_count":28,"module_wp":float("nan")},estimate["arrays"][1]]}):
    try:profile.validate_scenario(bad)
    except ValueError:pass
    else:raise AssertionError("invalid estimated profile accepted")
print("RAKURS_V78_ESTIMATED_CAPACITY_ISOLATION=PASS")

# V78: independent thermal scenarios preserve legacy defaults and affect only
# the selected array, across the same POA/temperature and clipping pipeline.
shared=m.optimization_parameters({"thermal":"1","noct":"45","gamma":"-.0035"})
separate=m.optimization_parameters({"thermal":"1","noct":"45","gamma":"-.0035","noct2":"55","gamma2":"-.004"})
assert m.optimization_yield(800,shared["arrays"][0],shared,25)==m.optimization_yield(800,separate["arrays"][0],separate,25)
assert math.isclose(m.optimization_yield(800,separate["arrays"][1],separate,25),.8*.8*(1-.004*35))
assert m.optimization_yield(800,separate["arrays"][1],separate,25)<m.optimization_yield(800,shared["arrays"][1],shared,25)
assert m.optimization_yield(800,separate["arrays"][1],{**separate,"thermal":False})==m.optimization_yield(800,opt["arrays"][1],opt)
for bad in ({"noct1":"nan"},{"noct2":"76"},{"gamma1":".01"},{"gamma2":"-.03"}):
    try:m.optimization_parameters(bad)
    except ValueError:pass
    else:raise AssertionError("invalid array thermal parameter")
with tempfile.TemporaryDirectory() as folder:
    p=Path(folder)/"cams.sqlite3"
    sparse=[(n.midnight(date(2025,month,1)),0.,100.,0.,100.,0.,100.,0.,100.,0.,1.) for month in range(1,13)]
    with patch.object(n,"connect_read",side_effect=lambda p:sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True)),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"):
        m.publish(sparse,meta,p)
        r=m.optimization_report(date(2025,1,1),"year",opt,p)
        assert all(v["hours"]==1 for v in r["monthly"])
        assert r["annual_eligible"] is False and r["strategies"]==[]
        lo=n.midnight(date(2025,1,1));hi=n.midnight(date(2026,1,1))
        m.publish([(t,*sparse[0][1:]) for t in range(lo,hi,3600)],meta,p)
        r=m.optimization_report(date(2025,1,1),"year",opt,p)
        assert r["annual_eligible"] is True and r["complete"]
        assert all(len(a["plans"])==4 for a in r["strategies"])
print("RAKURS_V78_THERMAL_ARRAY_ISOLATION_AND_ANNUAL_COVERAGE=PASS")

# V78: constant optical transmission is an explicit scenario, not a horizon
# estimate. Fast and component models agree; unshaded defaults remain exact.
for bad in ({"beam_transmission1":"nan"},{"diffuse_transmission2":"-1"},{"beam_transmission2":"1.01"},{"diffuse_transmission1":True}):
    try:m.scenario_parameters(bad)
    except ValueError:pass
    else:raise AssertionError("invalid optical transmission")
shade=m.scenario_parameters({"tilt1":60,"azimuth1":180,"kwp1":10,"beam_transmission1":.4,"diffuse_transmission1":.7})
a=shade["arrays"][0]
for tilt in (0,10,60,85,90):
    a={**a,"tilt":tilt}
    before=m.poa(row,vectors,{**a,"beam_transmission":1,"diffuse_transmission":1},.2)
    after=m.poa(row,vectors,a,.2)
    assert math.isclose(after["beam_wh_m2"],before["beam_wh_m2"]*.4)
    assert math.isclose(after["diffuse_wh_m2"],before["diffuse_wh_m2"]*.7)
    assert after["reflected_wh_m2"]==before["reflected_wh_m2"]
    assert after["poa_wh_m2"]<=before["poa_wh_m2"]
    daylight=[v for v in vectors if v[2]>0]
    assert math.isclose(after["poa_wh_m2"],m.prepared_poa(row,daylight,m.prepared_geometry(tilt,180),.2,*m.transmission(a)),abs_tol=1e-9)
assert m.transmission(shade["arrays"][1])==(1.,1.)
with tempfile.TemporaryDirectory() as folder:
    p=Path(folder)/"cams.sqlite3"
    with patch.object(n,"connect_read",side_effect=lambda p:sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True)),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"),patch.object(m,"sun_vector",return_value=(0,-.866025403784,.5)):
        m.publish(rows,meta,p)
        common={"tilt1":60,"tilt2":60,"azimuth1":180,"azimuth2":180,"kwp1":10,"kwp2":10}
        p1=m.optimization_parameters(common)
        p2=m.optimization_parameters({**common,"beam_transmission1":0,"diffuse_transmission1":0})
        first=m.hourly_potential(lo=rows[0][0],hi=rows[-1][0]+3600,params=p1,path=p)
        second=m.hourly_potential(lo=rows[0][0],hi=rows[-1][0]+3600,params=p2,path=p)
        assert first.keys()==second.keys()
        assert all(first[t][2]==second[t][2] for t in first)
        assert any(first[t][1]["scenario_kwh"]>second[t][1]["scenario_kwh"] for t in first)
        full=m.optimization_report(date(2025,1,1),"month",p1,p)
        partial=m.optimization_report(date(2025,1,1),"month",p2,p)
        assert full["hours"]==partial["hours"] and full["arrays"][1]==partial["arrays"][1]
        assert partial["arrays"][0]["baseline"]["scenario_kwh"]<full["arrays"][0]["baseline"]["scenario_kwh"]
print("RAKURS_V78_OPTICAL_TRANSMISSION_AND_ARRAY_ISOLATION=PASS")

# V78: horizon mask periodic interpolation and exact all-sun-up denominator.
mask=(30.,)+(0.,)*11
assert m.horizon_elevation(mask,345)==15 and m.horizon_elevation(mask,-15)==15
assert m.horizon_elevation(mask,360)==30 and m.horizon_elevation(mask,30)==0
for bad in ("","0,0","90,"*11+"91","0,"*11+"nan","0,"*11+"-1","0,"*11+"1e1","0,"*12):
    try:m.scenario_parameters({"horizon1":bad})
    except ValueError:pass
    else:raise AssertionError("invalid horizon")
v1=(0,math.sqrt(.96),.2)
v2=(0,-math.sqrt(.96),.2)
daylight=[v1,v2]
assert m.visible_daylight(daylight,mask)==[v2]
a={"slot":1,"tilt":0,"azimuth":180,"kwp":10,"pr":.8,"horizon_deg":list(mask)}
before=m.poa(row,daylight,{**a,"horizon_deg":[0]*12},.2)
after=m.poa(row,daylight,a,.2)
assert math.isclose(after["beam_wh_m2"],before["beam_wh_m2"]/2)
assert after["diffuse_wh_m2"]==before["diffuse_wh_m2"]
assert m.poa(row,daylight,{**a,"horizon_deg":[90]*12},.2)["beam_wh_m2"]==0
for tilt in (0,30,60,85,90):
    a={**a,"tilt":tilt,"azimuth":0}
    reference=m.poa(row,daylight,a,.2)
    fast=m.prepared_poa(row,daylight,m.prepared_geometry(tilt,0),.2,*m.transmission(a),m.horizon_mask(a))
    assert math.isclose(reference["poa_wh_m2"],fast,abs_tol=1e-9)
# One blocked half-hour must reduce direct energy, not renormalize the
# remaining visible interval to a full hour.
a={**a,"tilt":0}
assert m.masked_beam(row,daylight,m.prepared_geometry(0,0),[v2])==row["bhi_wh_m2"]/2
with tempfile.TemporaryDirectory() as folder:
    p=Path(folder)/"cams.sqlite3"
    with patch.object(n,"connect_read",side_effect=lambda p:sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True)),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"),patch.object(m,"sun_vector",return_value=(0,-.866025403784,.5)):
        m.publish(rows,meta,p)
        common={"tilt1":60,"tilt2":60,"azimuth1":180,"azimuth2":180,"kwp1":10,"kwp2":10}
        p1=m.optimization_parameters(common)
        p2=m.optimization_parameters({**common,"horizon1":",".join(["90"]*12)})
        first=m.hourly_potential(rows[0][0],rows[-1][0]+3600,p1,p)
        second=m.hourly_potential(rows[0][0],rows[-1][0]+3600,p2,p)
        assert first.keys()==second.keys()
        assert all(first[t][2]==second[t][2] for t in first)
        assert any(first[t][1]["scenario_kwh"]>second[t][1]["scenario_kwh"] for t in first)
        full=m.optimization_report(date(2025,1,1),"month",p1,p)
        blocked=m.optimization_report(date(2025,1,1),"month",p2,p)
        assert full["hours"]==blocked["hours"] and full["arrays"][1]==blocked["arrays"][1]
        assert blocked["arrays"][0]["baseline"]["scenario_kwh"]<full["arrays"][0]["baseline"]["scenario_kwh"]
print("RAKURS_V78_HORIZON_MASK_INTERPOLATION_AND_COVERAGE=PASS")

# V83: over-vertical physical baseline must never be clamped to 90 degrees.
from standalone import profile_v78_seasonal_readonly as seasonal
over=m.scenario_parameters({"tilt2":95,"azimuth2":130,"kwp2":5.6})
assert over["arrays"][1]["tilt"]==95
for invalid in (-1,181):
    try:m.scenario_parameters({"tilt2":invalid})
    except ValueError:pass
    else:raise AssertionError("out-of-domain tilt accepted")
a=over["arrays"][1]
row95={"ghi_wh_m2":600,"bhi_wh_m2":400,"dhi_wh_m2":200,"bni_wh_m2":800}
vec95=[(0,-.866025403784,.5)]*12
assert math.isclose(m.poa(row95,vec95,a,.2)["poa_wh_m2"],m.prepared_poa(row95,vec95,m.prepared_geometry(95,130),.2),abs_tol=1e-9)
diffuse_only=dict(row95,bni_wh_m2=0,bhi_wh_m2=0,ghi_wh_m2=200)
r=m.poa(diffuse_only,[],a,.2)
assert math.isclose(r["diffuse_wh_m2"],200*(1+math.cos(math.radians(95)))/2,abs_tol=1e-9)
assert r["diffuse_wh_m2"]<100 and r["reflected_wh_m2"]>20
cfg95=profile.default_profile()
cfg95["arrays"][1].update(tilt=95,azimuth=130,kwp=5.6,confirmed=["tilt","azimuth","kwp"])
cfg95["arrays"][0].update(kwp=19.6,confirmed=["tilt","azimuth","kwp"])
cfg95=profile.validate(cfg95)
assert profile.parameters(cfg95)["tilt2"]==95
with patch.object(profile,"load",return_value=cfg95),patch.object(pvforecast.weather,"load_config",return_value={"latitude":47.899333,"longitude":33.357694}),patch.object(pvforecast,"load_config",return_value=None):
    readiness=pvforecast.forecast_readiness()
    assert readiness["slots"][1]["provider_tilt_supported"] is False
    assert not readiness["ready_to_configure"]
with tempfile.TemporaryDirectory() as directory:
    p=Path(directory)/"cams.sqlite3"
    with patch.object(n,"connect_read",side_effect=lambda p:(p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"),patch.object(m,"sun_vector",return_value=(0,-.866025403784,.5)):
        m.publish(rows,meta,p)
        r=m.optimization_report(date(2025,1,1),"year",m.optimization_parameters({"tilt2":95,"azimuth2":130,"kwp2":5.6}),p)
        assert r["arrays"][1]["baseline"]["tilt"]==95
        assert len(r["arrays"][1]["candidates"])==19
        month=r["monthly"][0]["arrays"][1]
        assert month["baseline"]["tilt"]==95
        assert month["baseline"]["specific_kwh_kwp"]==r["arrays"][1]["baseline"]["specific_kwh_kwp"]
        assert len(month["candidates"])==19
        assert not r["annual_eligible"]
        synthetic={"monthly":[{"month":1,"hours":1,"expected_hours":1,"arrays":[month]}]}
        assert seasonal.monthly_grid(synthetic,2)[1][95]==month["baseline"]["specific_kwh_kwp"]
print("RAKURS_V83_PV2_OVER_VERTICAL_BASELINE_AND_FORECAST_GATE=PASS")

import unittest

# V166 geometry scenario: independent bounded grids and fixed refinement, including 95 degrees.
class GeometryScenarioTests(unittest.TestCase):
    def test_independent_bounds_refinement_and_marginal_gain(self):
        limits={"basis":"geometry_plane","tilt1":"60","tilt2":"95","azimuth2":"130","kwp1":"18.48","kwp2":"5.28",
                "tilt_min1":"47","tilt_max1":"72","tilt_min2":"95","tilt_max2":"95"}
        bounded=m.optimization_parameters(limits)
        assert bounded["arrays"][0]["candidate_tilts"]==[47,50,55,60,65,70,72]
        assert bounded["arrays"][1]["candidate_tilts"]==[95]
        assert all(a["tilt_bounds"]["verified"] is False for a in bounded["arrays"])
        for bad in ({"tilt_min1":73},{"tilt_max2":94},{"tilt_min1":-1},{"tilt_max1":181},{"tilt_max1":72.5}):
            try:m.optimization_parameters(dict(limits,**bad))
            except ValueError:pass
            else:raise AssertionError("invalid scenario bounds")
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/"cams.sqlite3"
            with patch.object(n,"connect_read",side_effect=lambda p:(p.stat(),sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True))[1]),patch.object(m.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=os.getgid())),patch.object(m.os,"chown"),patch.object(m,"sun_vector",return_value=(0,-.866025403784,.5)):
                m.publish(rows,meta,p)
                report=m.optimization_report(date(2025,1,1),"year",bounded,p)
                assert report["hours"]>0
                for a,expected in zip(report["arrays"],bounded["arrays"]):
                    assert [c["tilt"] for c in a["candidates"]]==expected["candidate_tilts"]
                    assert expected["tilt_bounds"]["min"]<=a["fixed_refinement"]["tilt"]<=expected["tilt_bounds"]["max"]
                    assert a["fixed_refinement"]["specific_kwh_kwp"]>=a["best_available"]["specific_kwh_kwp"]-1e-6
                    assert a["fixed_refinement"]["hours"]==report["hours"]
                    for month in report["monthly"]:
                        assert [c["tilt"] for c in month["arrays"][a["slot"]-1]["candidates"]]==expected["candidate_tilts"]
                assert report["arrays"][1]["best_tilts"]==[95]
                assert report["arrays"][1]["fixed_refinement"]["candidate_tilts"]==[95]
                assert report["arrays"][1]["gain_pct"]==0
                # The other year has no source hours. No annual recommendation.
                multi=m.multiyear_optimization([2025,2026],bounded,p)
                assert multi["state"]=="no_data"
                assert not multi["annual_eligible"]
                assert [c["tilt"] for c in multi["arrays"][1]["candidates"]]==[95]
                assert multi["site_strategy"]["plans"]==[]
        synthetic_arrays=[{"slot":a["slot"],"baseline":{"specific_kwh_kwp":100}} for a in bounded["arrays"]]
        synthetic_plans=[{"slot":1,"plans":[{"max_changes":0,"specific_kwh_kwp":100,"changes":0},
                                          {"max_changes":2,"specific_kwh_kwp":110,"changes":2}]},
                         {"slot":2,"plans":[{"max_changes":0,"specific_kwh_kwp":100,"changes":0},
                                          {"max_changes":2,"specific_kwh_kwp":100,"changes":0}]}]
        site=m.site_strategy_summary(bounded,synthetic_plans,synthetic_arrays)
        assert site["plans"][1]["mechanical_changes_total"]==2
        assert site["plans"][1]["additional_changes_vs_previous"]==2
        assert math.isclose(site["plans"][1]["additional_kwh_per_extra_change"],92.4)
        assert site["mechanical_range_verified"] is False
        print("V166_GEOMETRY_INDEPENDENT_BOUNDS_REFINEMENT_AND_MARGINAL_GAIN=PASS")
