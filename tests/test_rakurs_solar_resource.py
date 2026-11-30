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

# V58: thermal coverage and clipping are separate from the original POA.
p=m.scenario_parameters({"thermal":"1","kwp1":"10","ac1":"3","optimize":"1"})
a=p["arrays"][0]
r=m.adjusted_energy({"specific_kwh_kwp":.8,"poa_wh_m2":1000},a,25,True)
assert r["adjusted_kwh"]==3 and r["clipped_kwh"]>0
assert m.adjusted_energy({"specific_kwh_kwp":.8,"poa_wh_m2":1000},a,None,True)["adjusted_kwh"] is None
assert m.adjusted_energy({"specific_kwh_kwp":.8,"poa_wh_m2":1000},a,None,False)["clipped_kwh"]==5
for bad in [{"thermal":"2"},{"ac1":"10"},{"kwp1":"10","ac1":"21"},{"gamma1":"1"}]:
    try:m.scenario_parameters(bad)
    except ValueError:pass
    else:raise AssertionError("bad V58 parameters")
r0={**flat,**m.adjusted_energy(flat,a,None,True)}
r1={**flat,**m.adjusted_energy(flat,a,20,True)}
s=m.poa_summary([r0,r1],2)
assert s["poa_wh_m2"]==1200 and s["adjusted_kwh"] is None and s["coverage"]["adjusted_kwh"]==1
row["stamp"]=m.stamp("2025-06-21T12:00:00")
c=m.tilt_curve([(row,vectors)],2025,180,.2)
assert c["angles"]==list(range(0,91,5)) and c["annual"]["hours"]==1
assert c["annual"]["best_tilt"] is None and c["annual"]["best_available_tilt"] is not None
assert c["months"][0]["best_available_tilt"] is None and c["months"][5]["hours"]==1
assert c["annual"]["curve_kwh_m2"][0]==.6
print("RAKURS_V58_TILT_THERMAL_CLIPPING_COVERAGE=PASS")
