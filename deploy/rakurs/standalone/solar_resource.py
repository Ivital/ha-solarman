"""Independent CAMS Radiation Service v4.6 archive; local CSV import only."""
import argparse
import csv
from datetime import datetime, timedelta
import fcntl
import grp
import hashlib
import io
import json
import math
import os
import re
from pathlib import Path
import sqlite3
import tempfile

from . import weather_history as nasa

DB=Path("/etc/rakurs/cams-solar.sqlite3")
HEADER="Observation period;TOA;Clear sky GHI;Clear sky BHI;Clear sky DHI;Clear sky BNI;GHI;BHI;DHI;BNI;Reliability"
COLS=("toa_wh_m2","clear_wh_m2","clear_bhi_wh_m2","clear_dhi_wh_m2","clear_bni_wh_m2","ghi_wh_m2","bhi_wh_m2","dhi_wh_m2","bni_wh_m2","reliability")
MAX_BYTES=20_000_000

def stamp(value):
    t=datetime.fromisoformat(value)
    if t.tzinfo is not None or t.minute or t.second or t.microsecond:
        raise ValueError("Expected aligned UT hour without offset")
    return int(t.replace(tzinfo=nasa.UTC).timestamp())

def parse_csv(raw, config):
    if len(raw)>MAX_BYTES:
        raise ValueError("CAMS CSV too large")
    metadata={}
    lines=[]
    header=False
    for line in raw.decode("utf-8-sig").splitlines():
        if line.startswith("#"):
            text=line[1:].strip()
            if text==HEADER:
                header=True
            elif ":" in text:
                k,v=text.split(":",1)
                metadata[k.strip()]=v.strip()
        elif line.strip():
            if not header:
                raise ValueError("Missing exact CAMS header")
            lines.append(line)
    if metadata.get("File format version")!="2" or not metadata.get("Title","").startswith("CAMS Radiation Service v4.6 all-sky irradiation"):
        raise ValueError("Unsupported CAMS product/version")
    if metadata.get("Time reference")!="Universal time (UT)" or metadata.get("Summarization (integration) period")!="0 year 0 month 0 day 1 h 0 min 0 s":
        raise ValueError("CAMS must be hourly UT")
    if metadata.get("uom")!='"Wh m-2" [unit]':
        raise ValueError("Unexpected radiation units")
    lat=float(metadata["Latitude (positive North, ISO 19115)"])
    lon=float(metadata["Longitude (positive East, ISO 19115)"])
    altitude=float(metadata["Altitude (m)"])
    if not all(math.isfinite(x) for x in (lat,lon,altitude)) or abs(lat-config["latitude"])>.0001 or abs(lon-config["longitude"])>.0001 or not -500<=altitude<=9000:
        raise ValueError("CAMS coordinates or altitude invalid for configured site")
    first=stamp(metadata["Date begin (ISO 8601)"])
    end=stamp(metadata["Date end (ISO 8601)"])
    if not nasa.utc_day_start(nasa.FIRST-timedelta(days=1))<=first<end<=int(datetime.now(nasa.UTC).timestamp()) or end-first>3*366*86400:
        raise ValueError("Invalid CAMS archive extent")
    rows=[]
    previous=first
    for row in csv.reader(lines,delimiter=";"):
        if len(row)!=11:
            raise ValueError("Invalid CAMS column count")
        a,b=map(stamp,row[0].split("/"))
        if a!=previous or b-a!=3600:
            raise ValueError("CAMS duplicate, gap or wrong interval")
        vals=[float(x) for x in row[1:]]
        if any(not math.isfinite(v) or not 0<=v<=2000 for v in vals[:-1]) or not math.isfinite(vals[-1]) or not 0<=vals[-1]<=1:
            raise ValueError("Invalid CAMS numeric value")
        if abs(vals[5]-vals[6]-vals[7])>.01 or abs(vals[1]-vals[2]-vals[3])>.01:
            raise ValueError("CAMS component balance failed")
        rows.append((a,*vals))
        previous=b
    if not rows or previous!=end:
        raise ValueError("CAMS file extent inconsistent")
    return rows,{"site":nasa.site_identity(config),"source":"CAMS Radiation Service v4.6",
                 "latitude":str(lat),"longitude":str(lon),"altitude_m":str(altitude),
                 "generated":metadata.get("File generated on",""),"sha256":hashlib.sha256(raw).hexdigest(),
                 "imported_at_utc":datetime.now(nasa.UTC).isoformat()}

def publish(rows,metadata,path=DB):
    gid=grp.getgrnam("rakurs").gr_gid
    with tempfile.NamedTemporaryFile(dir=path.parent,prefix=".cams-stage-",delete=False) as stream:
        tmp=Path(stream.name)
    try:
        # Replacement requires the full old time span, not a destructive partial update.
        if path.exists():
            old=nasa.connect_read(path)
            try:
                old_metadata=dict(old.execute("SELECT key,value FROM metadata"))
                lo,hi=old.execute("SELECT min(stamp),max(stamp) FROM solar").fetchone()
                if old_metadata.get("site")!=metadata["site"] or lo<rows[0][0] or hi>rows[-1][0]:
                    raise ValueError("CAMS replacement would lose old coverage or change site")
            finally:old.close()
        con=sqlite3.connect(tmp)
        try:
            with con:
                con.execute("CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
                con.execute("CREATE TABLE solar(stamp INTEGER PRIMARY KEY,"+",".join(c+" REAL NOT NULL" for c in COLS)+")")
                con.executemany("INSERT INTO solar VALUES("+",".join("?" for _ in range(1+len(COLS)))+")",rows)
                con.executemany("INSERT INTO metadata VALUES(?,?)",metadata.items())
            if con.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
                raise ValueError("CAMS integrity failure")
        finally:con.close()
        os.chown(tmp,0,gid)
        os.chmod(tmp,0o640)
        with tmp.open("rb") as stream:os.fsync(stream.fileno())
        os.replace(tmp,path)
        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:tmp.unlink(missing_ok=True)

def merge_archive(rows, metadata, path=DB):
    """Import a validated contiguous segment without downgrading existing hours.

    The caller holds the same exclusive archive lock as replacement imports.
    Higher reliability wins as an entire vector; no component mixing.
    """
    incoming={r[0]:r for r in rows}
    if not rows or len(incoming)!=len(rows):
        raise ValueError("Invalid CAMS segment")
    if not path.exists():
        publish(rows,metadata,path)
        return {"added":len(rows),"improved":0,"preserved":0}
    old=nasa.connect_read(path)
    try:
        previous=dict(old.execute("SELECT key,value FROM metadata"))
        if previous.get("site")!=metadata["site"] or previous.get("source")!=metadata["source"]:
            raise ValueError("CAMS merge site or source mismatch")
        if not math.isclose(float(previous["altitude_m"]),float(metadata["altitude_m"]),rel_tol=0,abs_tol=.01):
            raise ValueError("CAMS merge altitude mismatch")
        existing={r[0]:r for r in old.execute("SELECT stamp,"+",".join(COLS)+" FROM solar")}
    finally:
        old.close()
    added=improved=preserved=0
    for stamp,row in incoming.items():
        if stamp not in existing:
            existing[stamp]=row
            added+=1
        elif row[-1]>existing[stamp][-1]:
            existing[stamp]=row
            improved+=1
        else:
            preserved+=1
    ordered=sorted(existing)
    if any(b-a!=3600 for a,b in zip(ordered,ordered[1:])):
        raise ValueError("CAMS segment would leave an archive gap")
    if added or improved:
        merged=dict(metadata)
        # The input hash is the last accepted segment, not the combined CSV.
        merged["last_segment_sha256"]=merged.pop("sha256")
        merged["archive_update_mode"]="incremental"
        merged["archive_rows"]=str(len(ordered))
        merged["archive_first_utc"]=nasa.iso(ordered[0])
        merged["archive_end_utc"]=nasa.iso(ordered[-1]+3600)
        merged["archive_rows_sha256"]=hashlib.sha256(json.dumps([existing[k] for k in ordered],separators=(",",":"),allow_nan=False).encode()).hexdigest()
        publish([existing[k] for k in ordered],merged,path)
    return {"added":added,"improved":improved,"preserved":preserved}

def refresh_window(today,last_stamp=None,overlap_days=7,max_days=31):
    """One bounded UTC request ending no later than yesterday."""
    if not 1<=overlap_days<=max_days<=31:
        raise ValueError("Invalid CAMS request window")
    earliest=nasa.FIRST-timedelta(days=1)
    latest=today-timedelta(days=1)
    if latest<earliest:
        raise ValueError("No published date window")
    if last_stamp is None:
        start=earliest
    else:
        day=datetime.fromtimestamp(last_stamp,nasa.UTC).date()
        if day>latest:
            raise ValueError("Archive extends beyond refresh boundary")
        start=max(earliest,day-timedelta(days=overlap_days-1))
    return start,min(latest,start+timedelta(days=max_days-1))

def solar_summary(rows, expected):
    values={}
    for col in ("ghi_wh_m2","clear_wh_m2"):
        v=[r[col] for r in rows]
        values[col]=round(sum(v),4) if v else None
    return {"hours":len(rows),"expected_hours":expected,"available_values":values,
            **{k:v if len(rows)==expected else None for k,v in values.items()}}

def aggregate(lo,hi,nasa_rows,cams_rows):
    n=[r for t,r in nasa_rows.items() if lo<=t<hi and r["ghi_wh_m2"] is not None and r["clear_wh_m2"] is not None]
    c=[r for t,r in cams_rows.items() if lo<=t<hi and r["reliability"]>0]
    nm={r["stamp"]:r for r in n}
    cm={r["stamp"]:r for r in c}
    overlap=sorted(nm.keys()&cm.keys())
    selected=[nm[t] if t in nm else cm[t] for t in sorted(nm.keys()|cm.keys())]
    expected=(hi-lo)//3600
    ns=solar_summary([nm[t] for t in overlap],expected)
    cs=solar_summary([cm[t] for t in overlap],expected)
    ng=ns["available_values"]["ghi_wh_m2"]
    cg=cs["available_values"]["ghi_wh_m2"]
    return {"nasa":solar_summary(n,expected),"cams":{**solar_summary(c,expected),
                "components":{k:round(sum(r[k] for r in c),4) if c else None for k in COLS if k!="reliability"},
                "reliability_mean":round(sum(r["reliability"] for r in c)/len(c),6) if c else None,
                "reliability_min":min((r["reliability"] for r in c),default=None),
                "reliability_below_one":sum(r["reliability"]<1 for r in c)},
            "selected":{**solar_summary(selected,expected),"source_hours":{"nasa":len(nm),"cams":len(cm.keys()-nm.keys())}},
            "overlap":{"hours":len(overlap),"nasa_ghi_wh_m2":ng,"cams_ghi_wh_m2":cg,
                       "cams_minus_nasa_pct":round(100*(cg-ng)/ng,4) if ng is not None and ng>0 else None}}

def report(day,period,path=DB,nasa_path=nasa.DB):
    intervals=nasa.bounds(day,period)
    lo,hi=intervals[0][0],intervals[-1][1]
    try:con=nasa.connect_read(path)
    except FileNotFoundError:return {"state":"not_imported","buckets":[]}
    try:
        con.row_factory=sqlite3.Row
        meta=dict(con.execute("SELECT key,value FROM metadata"))
        extent=con.execute("SELECT min(stamp),max(stamp) FROM solar").fetchone()
        c={r["stamp"]:dict(r) for r in con.execute("SELECT * FROM solar WHERE stamp>=? AND stamp<?",(lo,hi))}
    finally:con.close()
    n={}
    try:con=nasa.connect_read(nasa_path)
    except FileNotFoundError:con=None
    if con is not None:
        try:
            con.row_factory=sqlite3.Row
            nm=dict(con.execute("SELECT key,value FROM metadata"))
            if nm.get("site")!=meta.get("site"):
                raise ValueError("CAMS and NASA site mismatch")
            n={r["stamp"]:dict(r) for r in con.execute("SELECT stamp,ghi_wh_m2,clear_wh_m2 FROM weather WHERE stamp>=? AND stamp<?",(lo,hi))}
        finally:con.close()
    return {"state":"available" if c or n else "no_data","source":"CAMS Radiation Service v4.6",
            "imported_at_utc":meta.get("imported_at_utc"),"sha256":meta.get("sha256"),
            "first_utc":nasa.iso(extent[0]),"end_utc":nasa.iso(extent[1]+3600),
            "summary":aggregate(lo,hi,n,c),
            "buckets":[{"start":nasa.iso(a),"end":nasa.iso(b),"label":label,**aggregate(a,b,n,c)} for a,b,label in intervals]}

def scenario_parameters(args):
    """No installed capacity is presumed. All inputs are scenario-only."""
    def num(key,default,low,high):
        raw=args.get(key,default)
        if isinstance(raw,bool):
            raise ValueError("Invalid scenario parameter")
        value=float(raw)
        if not math.isfinite(value) or not low<=value<=high:
            raise ValueError("Invalid scenario parameter: "+key)
        return value
    arrays=[]
    for slot in (1,2):
        suffix=str(slot)
        cap=args.get("kwp"+suffix,"")
        arrays.append({"slot":slot,"tilt":num("tilt"+suffix,51 if slot==1 else 95,0,180),
                       "azimuth":num("azimuth"+suffix,198 if slot==1 else 108,0,360)%360,
                       "kwp":None if cap in ("",None) else num("kwp"+suffix,0,0.01,1000),
                       "pr":num("pr"+suffix,.8,.1,1)})
    for a in arrays:
        for key in ("beam_transmission","diffuse_transmission"):
            field=key+str(a["slot"])
            if field in args:
                a[key]=num(field,1,0,1)
        field="horizon"+str(a["slot"])
        if field in args:
            raw=args[field]
            if not isinstance(raw,str) or len(raw)>120 or not re.fullmatch(r"[0-9]{1,2}(?:\.[0-9])?(?:,[0-9]{1,2}(?:\.[0-9])?){11}",raw):
                raise ValueError("Horizon requires 12 angles in 30 degree azimuth steps")
            angles=[float(v) for v in raw.split(",")]
            if any(v>90 for v in angles):
                raise ValueError("Horizon elevation outside 0..90")
            a["horizon_deg"]=angles
    return {"arrays":arrays,"albedo":num("albedo",.2,0,1)}

def sun_vector(stamp,latitude,longitude):
    """NOAA fractional-year approximation, geometric ENU unit vector."""
    t=datetime.fromtimestamp(stamp,nasa.UTC)
    day=t.timetuple().tm_yday
    hour=t.hour+t.minute/60+t.second/3600
    days=366 if t.replace(month=12,day=31).timetuple().tm_yday==366 else 365
    g=2*math.pi/days*(day-1+(hour-12)/24)
    eq=229.18*(.000075+.001868*math.cos(g)-.032077*math.sin(g)-.014615*math.cos(2*g)-.040849*math.sin(2*g))
    decl=.006918-.399912*math.cos(g)+.070257*math.sin(g)-.006758*math.cos(2*g)+.000907*math.sin(2*g)-.002697*math.cos(3*g)+.00148*math.sin(3*g)
    h=math.radians((hour*60+eq+4*longitude)/4-180)
    lat=math.radians(latitude)
    return (-math.cos(decl)*math.sin(h),
            math.cos(lat)*math.sin(decl)-math.sin(lat)*math.cos(decl)*math.cos(h),
            math.sin(lat)*math.sin(decl)+math.cos(lat)*math.cos(decl)*math.cos(h))

def projection(vectors,tilt,azimuth):
    b,z=map(math.radians,(tilt,azimuth))
    normal=(math.sin(b)*math.sin(z),math.sin(b)*math.cos(z),math.cos(b))
    # Hourly DNI energy distributed uniformly over geometric sun-up samples.
    daylight=[v for v in vectors if v[2]>0]
    if not daylight:return None
    return sum(max(0,min(1,sum(a*b for a,b in zip(v,normal)))) for v in daylight)/len(daylight)

def prepared_geometry(tilt,azimuth):
    """Invariant trigonometry for a candidate plane."""
    b,z=map(math.radians,(tilt,azimuth))
    return (tilt,math.sin(b)*math.sin(z),math.sin(b)*math.cos(z),math.cos(b))


def transmission(array):
    return array.get("beam_transmission",1.),array.get("diffuse_transmission",1.)


def horizon_mask(array):
    values=array.get("horizon_deg",())
    return tuple(values) if any(values) else ()


def horizon_elevation(mask,azimuth):
    """Periodic linear interpolation, samples at 0,30,...330 degrees."""
    pos=(azimuth%360)/30
    i=int(pos)
    f=pos-i
    return mask[i]*(1-f)+mask[(i+1)%12]*f


def visible_daylight(daylight,mask):
    if not mask:
        return daylight
    return [v for v in daylight if math.degrees(math.asin(max(-1,min(1,v[2]))))>
            horizon_elevation(mask,math.degrees(math.atan2(v[0],v[1])))]


def masked_beam(row,daylight,geometry,visible):
    tilt,nx,ny,nz=geometry
    if tilt==0:
        if not row["bhi_wh_m2"]:
            return 0.
        if not daylight:
            return None
        return row["bhi_wh_m2"]*sum(v[2] for v in visible)/sum(v[2] for v in daylight)
    if not row["bni_wh_m2"]:
        return 0.
    if not daylight:
        return None
    # Blocked samples contribute zero; denominator remains all sun-up samples.
    return row["bni_wh_m2"]*sum(max(0,min(1,x*nx+y*ny+z*nz)) for x,y,z in visible)/len(daylight)


def plane_key(array,tilt):
    return (tilt,array["azimuth"],*transmission(array),horizon_mask(array))


def needs_sun(row,params):
    return row["bni_wh_m2"]>0 or (row["bhi_wh_m2"]>0 and any(horizon_mask(a) for a in params["arrays"]))


def prepared_projections(row,daylight,geometries,albedo):
    masks={key[4] for key in geometries if key[4]}
    visibility={mask:visible_daylight(daylight,mask) for mask in masks}
    return {key:prepared_poa(row,daylight,g,albedo,*key[2:],visible=visibility.get(key[4]))
            for key,g in geometries.items()}


def prepared_poa(row,daylight,geometry,albedo,beam_factor=1.,diffuse_factor=1.,horizon=(),visible=None):
    """Same scalar POA model as poa(), with geometry and daylight precomputed."""
    tilt,nx,ny,nz=geometry
    if horizon:
        beam=masked_beam(row,daylight,geometry,visible_daylight(daylight,horizon) if visible is None else visible)
        if beam is None:
            return None
        return beam*beam_factor+row["dhi_wh_m2"]*(1+nz)/2*diffuse_factor+row["ghi_wh_m2"]*albedo*(1-nz)/2
    if tilt==0:
        if beam_factor==diffuse_factor==1:
            return row["ghi_wh_m2"]
        return row["bhi_wh_m2"]*beam_factor+row["dhi_wh_m2"]*diffuse_factor
    dni=row["bni_wh_m2"]
    if dni and not daylight:
        return None
    # No direct radiation means no projection work is needed.
    beam=dni*(sum(max(0,min(1,x*nx+y*ny+z*nz)) for x,y,z in daylight)/len(daylight)) if dni else 0.
    diffuse=row["dhi_wh_m2"]*(1+nz)/2
    reflected=row["ghi_wh_m2"]*albedo*(1-nz)/2
    return beam*beam_factor+diffuse*diffuse_factor+reflected


def poa(row,vectors,array,albedo):
    b=math.radians(array["tilt"])
    horizon=horizon_mask(array)
    if horizon:
        daylight=[v for v in vectors if v[2]>0]
        beam=masked_beam(row,daylight,prepared_geometry(array["tilt"],array["azimuth"]),visible_daylight(daylight,horizon))
        if beam is None:
            return None
    elif array["tilt"]==0:
        # Preserve measured horizontal components exactly at zero tilt.
        beam=row["bhi_wh_m2"]
    else:
        factor=projection(vectors,array["tilt"],array["azimuth"])
        if factor is None and row["bni_wh_m2"]>0:
            # Geometry and source disagree around horizon; do not fabricate.
            return None
        beam=row["bni_wh_m2"]*(factor or 0)
    diffuse=row["dhi_wh_m2"]*(1+math.cos(b))/2
    reflected=row["ghi_wh_m2"]*albedo*(1-math.cos(b))/2
    beam_factor,diffuse_factor=transmission(array)
    beam*=beam_factor
    diffuse*=diffuse_factor
    total=beam+diffuse+reflected
    if array["tilt"]==0 and not horizon and beam_factor==diffuse_factor==1:
        total=row["ghi_wh_m2"]
    energy=None if array["kwp"] is None else total/1000*array["kwp"]*array["pr"]
    return {"poa_wh_m2":total,"beam_wh_m2":beam,"diffuse_wh_m2":diffuse,
            "reflected_wh_m2":reflected,"specific_kwh_kwp":total/1000*array["pr"],
            "scenario_kwh":energy}

POA_FIELDS=("poa_wh_m2","beam_wh_m2","diffuse_wh_m2","reflected_wh_m2","specific_kwh_kwp","scenario_kwh")

def poa_summary(rows,expected):
    sums={}
    for key in POA_FIELDS:
        values=[r[key] for r in rows if r[key] is not None]
        sums[key]=round(sum(values),6) if values else None
    return {"hours":len(rows),"expected_hours":expected,"available_values":sums,
            **{k:v if len(rows)==expected else None for k,v in sums.items()}}

def scenario_report(day,period,params,path=DB,nasa_path=nasa.DB):
    intervals=nasa.bounds(day,period)
    lo,hi=intervals[0][0],intervals[-1][1]
    try:con=nasa.connect_read(path)
    except FileNotFoundError:return {"state":"not_imported","buckets":[]}
    try:
        con.row_factory=sqlite3.Row
        meta=dict(con.execute("SELECT key,value FROM metadata"))
        latitude,longitude=map(float,json.loads(meta["site"]))
        records=[dict(r) for r in con.execute("SELECT * FROM solar WHERE stamp>=? AND stamp<? AND reliability>0 ORDER BY stamp",(lo,hi))]
    finally:con.close()
    model={1:{},2:{}}
    temps={}
    if params.get("thermal"):
        try:con=nasa.connect_read(nasa_path)
        except FileNotFoundError:con=None
        if con is not None:
            try:
                nm=dict(con.execute("SELECT key,value FROM metadata"))
                if nm.get("site")!=meta.get("site"):raise ValueError("CAMS and NASA site mismatch")
                temps=dict(con.execute("SELECT stamp,temperature_c FROM weather WHERE stamp>=? AND stamp<? AND temperature_c IS NOT NULL",(lo,hi)))
            finally:con.close()
    for row in records:
        t=row["stamp"]
        temp=temps.get(t)
        if params.get("thermal") and (temp is None or not math.isfinite(temp)):continue
        vectors=[sun_vector(t+offset,latitude,longitude) for offset in range(150,3600,300)]
        for array in params["arrays"]:
            result=poa(row,vectors,array,params["albedo"])
            if result is not None:
                if params.get("thermal") or array.get("ac_kw") is not None:
                    specific=optimization_yield(result["poa_wh_m2"],array,params,temp)
                    result["specific_kwh_kwp"]=specific
                    result["scenario_kwh"]=specific*array["kwp"] if array["kwp"] is not None else None
                model[array["slot"]][t]=result
    def bucket(a,b):
        expected=(b-a)//3600
        common=set(model[1])&set(model[2])
        arrays=[{"slot":slot,**poa_summary([r for t,r in model[slot].items() if a<=t<b],expected)} for slot in (1,2)]
        both=[t for t in common if a<=t<b]
        values=[model[slot][t]["scenario_kwh"] for t in both for slot in (1,2)]
        total=round(sum(values),6) if values and all(v is not None for v in values) else None
        return {"arrays":arrays,"common_hours":len(both),"expected_hours":expected,
                "available_total_kwh":total,"total_kwh":total if len(both)==expected else None}
    return {"state":"available" if any(model.values()) else "no_data","source":"CAMS Radiation Service v4.6",
            "model":"hourly_dni_uniform_daylight_isotropic_v1","scenario":params,
            "temperature_source":"NASA POWER" if params.get("thermal") else None,
            "summary":bucket(lo,hi),"buckets":[{"start":nasa.iso(a),"end":nasa.iso(b),"label":label,**bucket(a,b)} for a,b,label in intervals]}


# V58: compare all candidate angles on exactly the same source hours.
OPTIMIZER_TILTS=tuple(range(0,91,5))

def optimization_parameters(args):
    params=scenario_parameters(args)
    def number(key,default,low,high):
        v=float(args.get(key,default))
        if not math.isfinite(v) or not low<=v<=high:
            raise ValueError("Invalid optimization parameter: "+key)
        return v
    thermal=args.get("thermal","0")
    if thermal not in ("0","1"):
        raise ValueError("Invalid thermal mode")
    params["thermal"]=thermal=="1"
    if args.get("basis")=="geometry_plane":
        params["basis"]="geometry_plane"
        params["candidate_tilts"]=list(range(0,96,5))
        # A calculated candidate range is not mechanical permission.
        params["mechanical_range_verified"]=False
    params["noct_c"]=number("noct",45,25,75)
    params["gamma_per_c"]=number("gamma",-.0035,-.02,0)
    for a in params["arrays"]:
        slot=str(a["slot"])
        # Optional independent thermal scenario values; legacy shared inputs
        # remain the defaults, without inventing module or mounting properties.
        if "noct"+slot in args:
            a["noct_c"]=number("noct"+slot,params["noct_c"],25,75)
        if "gamma"+slot in args:
            a["gamma_per_c"]=number("gamma"+slot,params["gamma_per_c"],-.02,0)
        if params.get("basis")=="geometry_plane":
            low=number("tilt_min"+slot,0,0,180)
            high=number("tilt_max"+slot,95,0,180)
            if low!=int(low) or high!=int(high) or low>high:
                raise ValueError("Invalid integer scenario tilt bounds")
            low,high=int(low),int(high)
            grid=set(range(((low+4)//5)*5,high+1,5))|{low,high}
            if low<=a["tilt"]<=high:grid.add(a["tilt"])
            a["candidate_tilts"]=sorted(grid)
            a["tilt_bounds"]={"min":low,"max":high,"verified":False,"basis":"operator_scenario" if "tilt_min"+slot in args or "tilt_max"+slot in args else "default_scenario"}
        elif "tilt_min"+slot in args or "tilt_max"+slot in args:
            raise ValueError("Tilt bounds require geometry_plane basis")
        raw=args.get("ac"+slot,"")
        a["ac_kw"]=None if raw in ("",None) else number("ac"+str(a["slot"]),0,.01,1000)
        if a["ac_kw"] is not None and a["kwp"] is None:
            raise ValueError("AC limit requires explicit DC capacity")
    return params

def optimization_bounds(day,period):
    if period in ("month","year"):
        intervals=nasa.bounds(day,period)
        return intervals[0][0],intervals[-1][1]
    if period!="season":
        raise ValueError("Invalid optimization period")
    y,m=day.year,day.month
    if m in (12,1,2):
        y=y if m==12 else y-1
        a,b=datetime(y,12,1).date(),datetime(y+1,3,1).date()
    else:
        first=3 if m<=5 else 6 if m<=8 else 9
        a,b=datetime(y,first,1).date(),datetime(y,first+3,1).date()
    return nasa.midnight(a),nasa.midnight(b)

def optimization_yield(poa_wh_m2,array,params,temperature=None):
    # PR is residual (non-temperature) loss when explicit thermal mode is used.
    factor=1.0
    if params["thermal"]:
        if temperature is None:
            raise ValueError("Temperature required")
        cell=temperature+(array.get("noct_c",params["noct_c"])-20)*poa_wh_m2/800
        factor=max(0,1+array.get("gamma_per_c",params["gamma_per_c"])*(cell-25))
    specific=poa_wh_m2/1000*array["pr"]*factor
    if array["ac_kw"] is not None:
        specific=min(specific,array["ac_kw"]/array["kwp"])
    return specific

def cyclic_tilt_schedule(months,max_changes,*,candidate_tilts=None):
    """Maximize energy on a recurring Jan-Dec schedule; count Dec-Jan change."""
    if len(months)!=12 or max_changes not in (0,2,4,12):
        raise ValueError("Invalid annual tilt schedule")
    tilts=OPTIMIZER_TILTS if candidate_tilts is None else tuple(candidate_tilts)
    if not tilts or len(tilts)>40 or tuple(sorted(set(tilts)))!=tilts:
        raise ValueError("Invalid tilt grid")
    if any(set(m)!=set(tilts) or any(not math.isfinite(v) or v<0 for v in m.values()) for m in months):
        raise ValueError("Invalid monthly yield grid")
    # Fixed plane is just the best annual sum. Preserve deterministic ties.
    if max_changes==0:
        totals={t:sum(m[t] for m in months) for t in tilts}
        first=tilts[0]
        for t in tilts:
            if totals[t]>totals[first]+1e-9:
                first=t
        return {"specific_kwh_kwp":round(totals[first],6),"changes":0,"tilts":[first]*12,"change_months":[]}
    best=None
    for first in tilts:
        states={(first,0):(months[0][first],(first,))}
        for month in months[1:]:
            nxt={}
            for (last,changes),(score,schedule) in states.items():
                for tilt in tilts:
                    count=changes+(last!=tilt)
                    if count>max_changes:
                        continue
                    key=(tilt,count)
                    value=score+month[tilt]
                    old=nxt.get(key)
                    if old is None or value>old[0]+1e-9:
                        nxt[key]=(value,schedule+(tilt,))
            states=nxt
        for (last,changes),(score,schedule) in states.items():
            count=changes+(last!=first)
            if count>max_changes:
                continue
            if best is None or score>best[0]+1e-9 or (abs(score-best[0])<=1e-9 and (count,schedule)<(best[1],best[2])):
                best=(score,count,schedule)
    score,count,schedule=best
    return {"specific_kwh_kwp":round(score,6),"changes":count,"tilts":list(schedule),
            "change_months":[i+1 for i in range(12) if schedule[i]!=schedule[i-1]]}


def site_strategy_summary(params,strategies,arrays):
    """Combine independent plane schedules using installed DC capacity.
    Limits are per-plane, not a global count of mechanical operations.
    """
    capacity={a["slot"]:a["kwp"] for a in params["arrays"]}
    if any(v is None for v in capacity.values()) or set(capacity)!={1,2}:
        return {"state":"capacity_missing","plans":[]}
    baseline=[a["baseline"].get("specific_kwh_kwp") for a in arrays]
    if len(baseline)!=2 or any(v is None for v in baseline):
        return {"state":"coverage_missing","plans":[]}
    base=sum(a["baseline"]["specific_kwh_kwp"]*capacity[a["slot"]] for a in arrays)
    groups={a["slot"]:{p["max_changes"]:p for p in a["plans"]} for a in strategies}
    result=[]
    previous=None
    previous_changes=None
    for limit in (0,2,4,12):
        if set(groups)!={1,2} or any(limit not in g for g in groups.values()):continue
        plans=[groups[slot][limit] for slot in (1,2)]
        total=sum(p["specific_kwh_kwp"]*capacity[slot] for slot,p in zip((1,2),plans))
        changes=sum(p["changes"] for p in plans)
        delta=total-previous if previous is not None else None
        extra=changes-previous_changes if previous_changes is not None else None
        result.append({"max_changes_per_plane":limit,"scenario_kwh":round(total,6),
            "gain_pct":round(100*(total-base)/base,4) if base>0 else None,
            "additional_kwh_vs_previous":round(total-previous,6) if previous is not None else None,
            "mechanical_changes_total":changes,"additional_changes_vs_previous":extra,
            "additional_kwh_per_extra_change":round(delta/extra,6) if extra is not None and extra>0 else None,
            "planes":[{"plane":slot,**p} for slot,p in zip((1,2),plans)]})
        previous=total
        previous_changes=changes
    return {"state":"available" if result else "annual_coverage_missing","baseline_kwh":round(base,6),
            "mechanical_range_verified":False,"limit_scope":"per_plane","plans":result}


def optimization_report(day,period,params,path=DB,nasa_path=nasa.DB):
    grids_by_slot={a["slot"]:tuple(a.get("candidate_tilts",params.get("candidate_tilts",OPTIMIZER_TILTS))) for a in params["arrays"]}
    lo,hi=optimization_bounds(day,period)
    expected=(hi-lo)//3600
    try:con=nasa.connect_read(path)
    except FileNotFoundError:return {"state":"not_imported","arrays":[]}
    try:
        con.row_factory=sqlite3.Row
        meta=dict(con.execute("SELECT key,value FROM metadata"))
        latitude,longitude=map(float,json.loads(meta["site"]))
        records=[dict(r) for r in con.execute("SELECT * FROM solar WHERE stamp>=? AND stamp<? AND reliability>0 ORDER BY stamp",(lo,hi))]
    finally:con.close()
    temps={}
    if params["thermal"]:
        try:con=nasa.connect_read(nasa_path)
        except FileNotFoundError:con=None
        if con is not None:
            try:
                nm=dict(con.execute("SELECT key,value FROM metadata"))
                if nm.get("site")!=meta.get("site"):
                    raise ValueError("CAMS and NASA site mismatch")
                temps=dict(con.execute("SELECT stamp,temperature_c FROM weather WHERE stamp>=? AND stamp<? AND temperature_c IS NOT NULL",(lo,hi)))
            finally:con.close()
    sums={a["slot"]:{t:[0.,0.] for t in sorted(set(grids_by_slot[a["slot"]])|{a["tilt"]})} for a in params["arrays"]}
    # Identical array geometries share hourly POA, even with different PR/DC/AC.
    planes={(a["slot"],tilt):plane_key(a,tilt) for a in params["arrays"] for tilt in sums[a["slot"]]}
    geometries={key:prepared_geometry(*key[:2]) for key in set(planes.values())}
    hours=0
    monthly=({i:{"hours":0,"values":{a["slot"]:{t:0. for t in sums[a["slot"]] } for a in params["arrays"]}} for i in range(1,13)} if period=="year" else None)
    for row in records:
        t=row["stamp"]
        temp=temps.get(t)
        if params["thermal"] and (temp is None or not math.isfinite(temp)):
            continue
        # No DNI: all candidates can be evaluated without solar-vector calculations.
        daylight=[v for offset in range(150,3600,300) if (v:=sun_vector(t+offset,latitude,longitude))[2]>0] if needs_sun(row,params) else []
        # Horizontal and tilted candidates must still share identical coverage.
        if needs_sun(row,params) and not daylight:
            continue
        projections=prepared_projections(row,daylight,geometries,params["albedo"])
        values=[]
        for a in params["arrays"]:
            for tilt in sums[a["slot"]]:
                p=projections[planes[a["slot"],tilt]]
                if p is None:
                    raise ValueError("Unexpected candidate coverage mismatch")
                values.append((a["slot"],tilt,p,optimization_yield(p,a,params,temp)))
        month=monthly[datetime.fromtimestamp(t,nasa.ZONE).month] if monthly is not None else None
        for slot,tilt,p,s in values:
            sums[slot][tilt][0]+=p
            sums[slot][tilt][1]+=s
            if month is not None:
                month["values"][slot][tilt]+=s
        if month is not None:
            month["hours"]+=1
        hours+=1
    arrays=[]
    for a in params["arrays"]:
        data=sums[a["slot"]]
        candidates=grids_by_slot[a["slot"]]
        def candidate(t):
            p,s=data[t]
            return {"tilt":t,"poa_wh_m2":round(p,6) if hours else None,
                    "specific_kwh_kwp":round(s,6) if hours else None,
                    "scenario_kwh":round(s*a["kwp"],6) if hours and a["kwp"] is not None else None}
        best=max((data[t][1] for t in candidates),default=0)
        winners=[t for t in candidates if math.isclose(data[t][1],best,rel_tol=1e-10,abs_tol=1e-8)] if hours and best>0 else []
        baseline=data[a["tilt"]][1]
        arrays.append({"slot":a["slot"],"candidates":[candidate(t) for t in candidates],
                       "baseline":candidate(a["tilt"]),"best_tilts":winners,
                       "best_available":candidate(winners[0]) if winners else None,
                       "gain_pct":round(100*(best-baseline)/baseline,4) if winners and baseline>0 else None})
    result={"state":"available" if hours else "no_data","source":"CAMS Radiation Service v4.6",
            "temperature_source":"NASA POWER" if params["thermal"] else None,
            "model":"hourly_dni_uniform_daylight_isotropic_v1",
            "period":period,"start":nasa.iso(lo),"end":nasa.iso(hi),
            "hours":hours,"expected_hours":expected,"complete":hours==expected,
            "scenario":params,"arrays":arrays}
    if monthly is not None:
        intervals=nasa.bounds(day,"year")
        baselines={a["slot"]:a["tilt"] for a in params["arrays"]}
        result["monthly"]=[{"month":i,"hours":m["hours"],"expected_hours":(intervals[i-1][1]-intervals[i-1][0])//3600,
                            "arrays":[{"slot":slot,"baseline":{"tilt":baselines[slot],"specific_kwh_kwp":round(data[baselines[slot]],6) if m["hours"] else None},"candidates":[{"tilt":t,"specific_kwh_kwp":round(data[t],6) if m["hours"] else None} for t in grids_by_slot[slot]]} for slot,data in m["values"].items()]} for i,m in monthly.items()]
        result["strategies"]=[]
        # A recurring schedule must not treat partially observed months as
        # lower-energy months. Retain candidate grids but withhold annual plans.
        result["annual_eligible"]=all(m["hours"]==m["expected_hours"] for m in result["monthly"])
        if result["annual_eligible"]:
            for a in arrays:
                slot=a["slot"]
                candidates=grids_by_slot[slot]
                grids=[{t:m["values"][slot][t] for t in candidates} for m in monthly.values()]
                baseline=a["baseline"]["specific_kwh_kwp"]
                strategies=[]
                if any(v>0 for m in grids for v in m.values()):
                    for limit in (0,2,4,12):
                        plan=cyclic_tilt_schedule(grids,limit,candidate_tilts=candidates)
                        plan["max_changes"]=limit
                        plan["gain_pct"]=round(100*(plan["specific_kwh_kwp"]-baseline)/baseline,4) if baseline and baseline>0 else None
                        strategies.append(plan)
                result["strategies"].append({"slot":slot,"plans":strategies})
    if params.get("basis")=="geometry_plane":
        result["site_strategy"]=site_strategy_summary(params,result.get("strategies",[]),result["arrays"])
        # Refine only fixed-angle optimum near the coarse winner; keep seasonal
        # DP on the bounded 5-degree grid. Same admitted source hours.
        refined={}
        limits={a["slot"]:a.get("tilt_bounds",{"min":0,"max":95}) for a in params["arrays"]}
        for a in arrays:
            if a["best_tilts"]:
                center=int(a["best_tilts"][0])
                bound=limits[a["slot"]]
                refined[a["slot"]]={t:0. for t in range(max(bound["min"],center-4),min(bound["max"],center+4)+1)}
                # Include fractional coarse winner itself: never report a worse fixed angle.
                refined[a["slot"]][a["best_tilts"][0]]=0.
        if refined:
            fine_planes={(a["slot"],t):plane_key(a,t) for a in params["arrays"] for t in refined.get(a["slot"],{})}
            fine_geom={k:prepared_geometry(*k[:2]) for k in set(fine_planes.values())}
            for row in records:
                stamp=row["stamp"];temp=temps.get(stamp)
                if params["thermal"] and (temp is None or not math.isfinite(temp)):continue
                daylight=[v for off in range(150,3600,300) if (v:=sun_vector(stamp+off,latitude,longitude))[2]>0] if needs_sun(row,params) else []
                if needs_sun(row,params) and not daylight:continue
                projected=prepared_projections(row,daylight,fine_geom,params["albedo"])
                for a in params["arrays"]:
                    for t in refined.get(a["slot"],{}):
                        refined[a["slot"]][t]+=optimization_yield(projected[fine_planes[a["slot"],t]],a,params,temp)
            for a in arrays:
                grid=refined.get(a["slot"])
                if not grid:continue
                best=max(grid,key=grid.get)
                a["fixed_refinement"]={"step_degrees":1,"tilt":best,"specific_kwh_kwp":round(grid[best],6),
                    "candidate_tilts":list(grid),"hours":hours,"local_refinement_only":True}
    return result


def hourly_potential(lo,hi,params,path=DB,nasa_path=nasa.DB):
    """Fixed scenario on independent resource hours; no inferred installed capacity."""
    try:con=nasa.connect_read(path)
    except FileNotFoundError:return {}
    try:
        con.row_factory=sqlite3.Row
        meta=dict(con.execute("SELECT key,value FROM metadata"))
        latitude,longitude=map(float,json.loads(meta["site"]))
        records=[dict(r) for r in con.execute("SELECT * FROM solar WHERE stamp>=? AND stamp<? AND reliability>0 ORDER BY stamp",(lo,hi))]
    finally:con.close()
    temps={}
    if params["thermal"]:
        try:con=nasa.connect_read(nasa_path)
        except FileNotFoundError:return {}
        try:
            if dict(con.execute("SELECT key,value FROM metadata")).get("site")!=meta.get("site"):
                raise ValueError("CAMS and NASA site mismatch")
            temps=dict(con.execute("SELECT stamp,temperature_c FROM weather WHERE stamp>=? AND stamp<? AND temperature_c IS NOT NULL",(lo,hi)))
        finally:con.close()
    planes={a["slot"]:plane_key(a,a["tilt"]) for a in params["arrays"]}
    geometry={p:prepared_geometry(*p[:2]) for p in set(planes.values())}
    out={}
    for row in records:
        t=row["stamp"]
        temp=temps.get(t)
        if params["thermal"] and (temp is None or not math.isfinite(temp)):continue
        daylight=[v for offset in range(150,3600,300) if (v:=sun_vector(t+offset,latitude,longitude))[2]>0] if needs_sun(row,params) else []
        if needs_sun(row,params) and not daylight:continue
        projected=prepared_projections(row,daylight,geometry,params["albedo"])
        values={}
        for a in params["arrays"]:
            poa_value=projected[planes[a["slot"]]]
            if poa_value is None:continue
            specific=optimization_yield(poa_value,a,params,temp)
            values[a["slot"]]={"poa_wh_m2":poa_value,"specific_kwh_kwp":specific,
                "scenario_kwh":specific*a["kwp"] if a["kwp"] is not None else None}
        out[t]=values
    return out


def multiyear_optimization(years,params,path=DB,nasa_path=nasa.DB):
    """Common UTC calendar hours, equal year weights, no missing-hour imputation."""
    grids_by_slot={a["slot"]:tuple(a.get("candidate_tilts",params.get("candidate_tilts",OPTIMIZER_TILTS))) for a in params["arrays"]}
    years=list(years)
    if not 2<=len(years)<=3 or years!=sorted(set(years)) or not all(2025<=y<=2100 for y in years):
        raise ValueError("Select two or three distinct ordered years")
    expected=[744,672,744,720,744,720,744,744,720,744,720,744]
    def bounds(y):
        return (int(datetime(y,1,1,tzinfo=nasa.UTC).timestamp()),
                int(datetime(y+1,1,1,tzinfo=nasa.UTC).timestamp()))
    def key(stamp):
        d=datetime.fromtimestamp(stamp,nasa.UTC)
        return None if (d.month,d.day)==(2,29) else (d.month,d.day,d.hour)
    base={"years":years,"alignment":"utc_month_day_hour_excluding_feb29",
          "source":"CAMS Radiation Service v4.6","temperature_source":"NASA POWER" if params["thermal"] else None,
          "scenario":params,"minimum_month_coverage_pct":95,"expected_hours":8760}
    try:con=nasa.connect_read(path)
    except FileNotFoundError:return {**base,"state":"not_imported","arrays":[]}
    try:
        con.row_factory=sqlite3.Row
        meta=dict(con.execute("SELECT key,value FROM metadata"))
        lat,lon=map(float,json.loads(meta["site"]))
        records=[{key(r["stamp"]):dict(r) for r in con.execute(
            "SELECT * FROM solar WHERE stamp>=? AND stamp<? AND reliability>0 ORDER BY stamp",bounds(y))
            if key(r["stamp"]) is not None} for y in years]
    finally:con.close()
    temps={}
    if params["thermal"]:
        try:con=nasa.connect_read(nasa_path)
        except FileNotFoundError:con=None
        if con is not None:
            try:
                nm=dict(con.execute("SELECT key,value FROM metadata"))
                if nm.get("site")!=meta.get("site"):raise ValueError("CAMS and NASA site mismatch")
                for y in years:
                    temps.update(con.execute("SELECT stamp,temperature_c FROM weather WHERE stamp>=? AND stamp<? AND temperature_c IS NOT NULL",bounds(y)))
            finally:con.close()
    tilts={a["slot"]:sorted(set(grids_by_slot[a["slot"]])|{a["tilt"]}) for a in params["arrays"]}
    planes={(a["slot"],t):plane_key(a,t) for a in params["arrays"] for t in tilts[a["slot"]]}
    geometries={k:prepared_geometry(*k[:2]) for k in set(planes.values())}
    grids=[{a["slot"]:[{t:0. for t in tilts[a["slot"]]} for _ in range(12)] for a in params["arrays"]} for y in years]
    counts=[0]*12
    for k in sorted(set.intersection(*(set(r) for r in records))):
        evaluated=[]
        for source in records:
            row=source[k];stamp=row["stamp"];temp=temps.get(stamp)
            if params["thermal"] and (temp is None or not math.isfinite(temp)):break
            daylight=[v for offset in range(150,3600,300) if (v:=sun_vector(stamp+offset,lat,lon))[2]>0] if needs_sun(row,params) else []
            if needs_sun(row,params) and not daylight:break
            projections=prepared_projections(row,daylight,geometries,params["albedo"])
            evaluated.append({a["slot"]:{t:optimization_yield(projections[planes[a["slot"],t]],a,params,temp) for t in tilts[a["slot"]]} for a in params["arrays"]})
        if len(evaluated)!=len(years):continue
        month=k[0]-1
        counts[month]+=1
        for i,values in enumerate(evaluated):
            for slot,values_by_tilt in values.items():
                for tilt,value in values_by_tilt.items():
                    grids[i][slot][month][tilt]+=value
    eligible=all(c*100>=95*e for c,e in zip(counts,expected))
    arrays=[]
    for a in params["arrays"]:
        slot=a["slot"]
        candidates_grid=grids_by_slot[slot]
        average=[{t:sum(g[slot][month][t] for g in grids)/len(years) for t in tilts[slot]} for month in range(12)]
        def avg_total(t):return sum(month[t] for month in average)
        baseline=avg_total(a["tilt"])
        candidates=[{"tilt":t,"specific_kwh_kwp":round(avg_total(t),6) if sum(counts) else None} for t in candidates_grid]
        best=max(candidates_grid,key=avg_total)
        monthly=[]
        for i,values in enumerate(average):
            usable=counts[i]*100>=95*expected[i] and max(values[t] for t in candidates_grid)>0
            monthly.append({"month":i+1,"hours":counts[i],"expected_hours":expected[i],
                            "best_tilts":[t for t in candidates_grid if usable and math.isclose(values[t],max(values[v] for v in candidates_grid),rel_tol=1e-10,abs_tol=1e-8)],
                            "candidates":[{"tilt":t,"specific_kwh_kwp":round(values[t],6) if counts[i] else None} for t in candidates_grid]})
        plans=[]
        if eligible and avg_total(best)>0:
            for limit in (0,2,4,12):
                plan=cyclic_tilt_schedule([{t:v[t] for t in candidates_grid} for v in average],limit,candidate_tilts=candidates_grid)
                plan["max_changes"]=limit
                plan["gain_pct"]=round(100*(plan["specific_kwh_kwp"]-baseline)/baseline,4) if baseline>0 else None
                plan["year_values"]=[{"year":y,"specific_kwh_kwp":round(sum(g[slot][i][t] for i,t in enumerate(plan["tilts"])),6)} for y,g in zip(years,grids)]
                plans.append(plan)
        arrays.append({"slot":slot,"baseline":{"tilt":a["tilt"],"specific_kwh_kwp":round(baseline,6) if sum(counts) else None},
                       "best_tilts":[t for t in candidates_grid if eligible and avg_total(best)>0 and math.isclose(avg_total(t),avg_total(best),rel_tol=1e-10,abs_tol=1e-8)],
                       "candidates":candidates,"monthly":monthly,"plans":plans})
    result={**base,"state":"available" if sum(counts) else "no_data","hours":sum(counts),
            "annual_eligible":eligible,"complete":counts==expected,
            "monthly":[{"month":i+1,"hours":c,"expected_hours":e} for i,(c,e) in enumerate(zip(counts,expected))],"arrays":arrays}
    if params.get("basis")=="geometry_plane":
        result["site_strategy"]=site_strategy_summary(params,arrays,arrays)
    return result


def matched_year_report(year_a,year_b,params,path=DB,nasa_path=nasa.DB):
    """Compare fixed array scenarios on identical UTC month/day/hour keys.

    February 29 is excluded from both years. Coverage is paired, never
    extrapolated. Geometry is evaluated at each year's actual timestamp.
    """
    if not (2025<=year_a<=2100 and 2025<=year_b<=2100 and year_a!=year_b):
        raise ValueError("Invalid comparison years")
    years=(year_a,year_b)
    def bounds(year):
        return (int(datetime(year,1,1,tzinfo=nasa.UTC).timestamp()),
                int(datetime(year+1,1,1,tzinfo=nasa.UTC).timestamp()))
    def key(stamp):
        d=datetime.fromtimestamp(stamp,nasa.UTC)
        return None if (d.month,d.day)==(2,29) else (d.month,d.day,d.hour)
    try:con=nasa.connect_read(path)
    except FileNotFoundError:return {"state":"not_imported","years":list(years)}
    try:
        con.row_factory=sqlite3.Row
        meta=dict(con.execute("SELECT key,value FROM metadata"))
        lat,lon=map(float,json.loads(meta["site"]))
        records=[{key(r["stamp"]):dict(r) for r in con.execute(
            "SELECT * FROM solar WHERE stamp>=? AND stamp<? AND reliability>0 ORDER BY stamp",bounds(y))
            if key(r["stamp"]) is not None} for y in years]
    finally:con.close()
    temps={}
    if params["thermal"]:
        try:con=nasa.connect_read(nasa_path)
        except FileNotFoundError:con=None
        if con is not None:
            try:
                nm=dict(con.execute("SELECT key,value FROM metadata"))
                if nm.get("site")!=meta.get("site"):
                    raise ValueError("CAMS and NASA site mismatch")
                for y in years:
                    temps.update(con.execute("SELECT stamp,temperature_c FROM weather WHERE stamp>=? AND stamp<? AND temperature_c IS NOT NULL",bounds(y)))
            finally:con.close()
    def bucket():
        return {"hours":0,"ghi":[0.,0.],"arrays":{a["slot"]:[[0.,0.],[0.,0.]] for a in params["arrays"]}}
    total=bucket()
    months={i:bucket() for i in range(1,13)}
    for k in sorted(records[0].keys() & records[1].keys()):
        values=[]
        for source in records:
            row=source[k]
            stamp=row["stamp"]
            temp=temps.get(stamp)
            if params["thermal"] and (temp is None or not math.isfinite(temp)):
                break
            vectors=[sun_vector(stamp+offset,lat,lon) for offset in range(150,3600,300)]
            if needs_sun(row,params) and not any(v[2]>0 for v in vectors):
                break
            out={}
            for a in params["arrays"]:
                p=poa(row,vectors,a,params["albedo"])
                if p is None:
                    break
                w=p["poa_wh_m2"]
                out[a["slot"]]=(w,optimization_yield(w,a,params,temp))
            if len(out)!=len(params["arrays"]):
                break
            values.append((row["ghi_wh_m2"],out))
        if len(values)!=2:
            continue
        for b in (total,months[k[0]]):
            b["hours"]+=1
            for i,(ghi,out) in enumerate(values):
                b["ghi"][i]+=ghi
                for slot,(w,s) in out.items():
                    b["arrays"][slot][i][0]+=w
                    b["arrays"][slot][i][1]+=s
    def summary(b,expected):
        def val(v):return round(v,6) if b["hours"] else None
        def change(a,z):return round(100*(z-a)/a,4) if b["hours"] and a>0 else None
        arrays=[]
        for a in params["arrays"]:
            pair=b["arrays"][a["slot"]]
            arrays.append({"slot":a["slot"],"values":[{"year":year,"poa_wh_m2":val(p[0]),"specific_kwh_kwp":val(p[1]),
                    "scenario_kwh":val(p[1]*a["kwp"]) if a["kwp"] is not None else None} for year,p in zip(years,pair)],
                    "delta_pct":change(pair[0][1],pair[1][1])})
        return {"hours":b["hours"],"expected_hours":expected,"ghi_wh_m2":[val(v) for v in b["ghi"]],"arrays":arrays}
    expected_months=[31,28,31,30,31,30,31,31,30,31,30,31]
    return {"state":"available" if total["hours"] else "no_data","years":list(years),
            "source":"CAMS Radiation Service v4.6","temperature_source":"NASA POWER" if params["thermal"] else None,
            "alignment":"utc_month_day_hour_excluding_feb29","scenario":params,
            "summary":summary(total,8760),
            "monthly":[{"month":i,**summary(months[i],expected_months[i-1]*24)} for i in range(1,13)]}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("csv",type=Path)
    parser.add_argument("--sha256",required=True)
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--merge",action="store_true",help="Non-destructive segment import; retain equal/higher reliability")
    args=parser.parse_args()
    if os.geteuid()!=0:
        parser.error("Run as root")
    from .solar_forecast import load_config
    config=load_config()
    if not config:
        raise SystemExit("Site configuration required")
    with args.csv.open("rb") as stream:raw=stream.read(MAX_BYTES+1)
    if hashlib.sha256(raw).hexdigest()!=args.sha256.lower():
        raise SystemExit("CSV SHA256 mismatch")
    rows,meta=parse_csv(raw,config)
    print("CAMS_ROWS="+str(len(rows)))
    print("CAMS_FIRST="+nasa.iso(rows[0][0]),"CAMS_END="+nasa.iso(rows[-1][0]+3600))
    print("CAMS_RELIABILITY_MIN="+str(min(r[-1] for r in rows)))
    print("CAMS_CSV_VALID=PASS")
    if args.apply:
        with open(str(DB)+".lock","a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if args.merge:
                print("CAMS_MERGE="+json.dumps(merge_archive(rows,meta),sort_keys=True))
            else:
                publish(rows,meta)
        print("CAMS_IMPORT=COMPLETE NASA_WRITES=0 MYSQL_WRITES=0 MODBUS_COMMANDS=0")

if __name__=="__main__":
    main()
