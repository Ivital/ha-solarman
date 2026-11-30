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
    def flag(key):
        value=args.get(key,"0")
        if value not in ("0","1"):
            raise ValueError("Invalid scenario flag: "+key)
        return value=="1"
    arrays=[]
    for slot in (1,2):
        suffix=str(slot)
        cap=args.get("kwp"+suffix,"")
        ac=args.get("ac"+suffix,"")
        if ac not in ("",None) and cap in ("",None):
            raise ValueError("AC limit requires DC capacity")
        arrays.append({"slot":slot,"tilt":num("tilt"+suffix,60,0,90),
                       "azimuth":num("azimuth"+suffix,220,0,360)%360,
                       "kwp":None if cap in ("",None) else num("kwp"+suffix,0,0.01,1000),
                       "pr":num("pr"+suffix,.8,.1,1),
                       "noct":num("noct"+suffix,45,20,80),
                       "gamma_pct":num("gamma"+suffix,-.35,-1,0),
                       "ac_kw":None if ac in ("",None) else num("ac"+suffix,0,.01,20)})
    return {"arrays":arrays,"albedo":num("albedo",.2,0,1),
            "thermal":flag("thermal"),"optimize":flag("optimize")}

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

def poa(row,vectors,array,albedo):
    b=math.radians(array["tilt"])
    if array["tilt"]==0:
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
    total=beam+diffuse+reflected
    if array["tilt"]==0:
        total=row["ghi_wh_m2"]
    energy=None if array["kwp"] is None else total/1000*array["kwp"]*array["pr"]
    return {"poa_wh_m2":total,"beam_wh_m2":beam,"diffuse_wh_m2":diffuse,
            "reflected_wh_m2":reflected,"specific_kwh_kwp":total/1000*array["pr"],
            "scenario_kwh":energy}

def adjusted_energy(result,array,ambient,thermal):
    """Approximate hourly mean NOCT model, then nonthermal PR and optional AC cap.
    No subhourly clipping or measured production is inferred.
    """
    base=result["specific_kwh_kwp"]
    if thermal:
        if ambient is None:
            return {"adjusted_specific_kwh_kwp":None,"adjusted_kwh":None,"clipped_kwh":None}
        cell=ambient+(array["noct"]-20)*result["poa_wh_m2"]/800
        base*=max(0,1+array["gamma_pct"]/100*(cell-25))
    cap=array.get("kwp")
    energy=base*cap if cap is not None else None
    limit=array.get("ac_kw")
    clipped=None
    if energy is not None and limit is not None:
        clipped=max(0,energy-limit)
        energy=min(energy,limit)
        base=energy/cap
    return {"adjusted_specific_kwh_kwp":base,"adjusted_kwh":energy,"clipped_kwh":clipped}

POA_FIELDS=("poa_wh_m2","beam_wh_m2","diffuse_wh_m2","reflected_wh_m2","specific_kwh_kwp","scenario_kwh",
            "adjusted_specific_kwh_kwp","adjusted_kwh","clipped_kwh")

def poa_summary(rows,expected):
    sums,coverage={},{}
    for key in POA_FIELDS:
        values=[r[key] for r in rows if r.get(key) is not None]
        coverage[key]=len(values)
        sums[key]=round(sum(values),6) if values else None
    return {"hours":len(rows),"expected_hours":expected,"available_values":sums,"coverage":coverage,
            **{k:v if coverage[k]==expected else None for k,v in sums.items()}}

def tilt_curve(records,year,azimuth,albedo):
    """0–90° in 5° steps, identical eligible hours for every tilt."""
    angles=list(range(0,91,5))
    trig=[(math.sin(math.radians(t)),math.cos(math.radians(t))) for t in angles]
    z=math.radians(azimuth)
    totals={m:[0.0]*len(angles) for m in range(1,13)}
    counts=dict.fromkeys(totals,0)
    for row,vectors in records:
        daylight=[v for v in vectors if v[2]>0]
        if not daylight and row["bni_wh_m2"]>0:
            continue
        m=datetime.fromtimestamp(row["stamp"],nasa.ZONE).month
        counts[m]+=1
        horizontal=[(v[0]*math.sin(z)+v[1]*math.cos(z),v[2]) for v in daylight]
        for i,(s,c) in enumerate(trig):
            if i==0:
                energy=row["ghi_wh_m2"]
            else:
                factor=sum(max(0,min(1,x*s+y*c)) for x,y in horizontal)/len(horizontal) if horizontal else 0
                energy=row["bni_wh_m2"]*factor+row["dhi_wh_m2"]*(1+c)/2+row["ghi_wh_m2"]*albedo*(1-c)/2
            totals[m][i]+=energy
    monthly=nasa.bounds(datetime(year,1,1).date(),"year")
    expected={i+1:(b-a)//3600 for i,(a,b,_) in enumerate(monthly)}
    def summarize(label,months):
        count=sum(counts[m] for m in months)
        required=sum(expected[m] for m in months)
        values=[round(sum(totals[m][i] for m in months)/1000,6) if count else None for i in range(len(angles))]
        # Do not present a partial month/season as a full-period optimum.
        best=max(range(len(angles)),key=lambda i:values[i]) if count else None
        return {"label":label,"hours":count,"expected_hours":required,"curve_kwh_m2":values,
                "best_available_tilt":angles[best] if best is not None else None,
                "best_tilt":angles[best] if best is not None and count==required else None,
                "best_available_kwh_m2":values[best] if best is not None else None,
                "gain_vs_60_pct":round(100*(values[best]/values[12]-1),4) if best is not None and values[12]>0 else None}
    return {"angles":angles,"year":year,"azimuth":azimuth,
            "annual":summarize(str(year),range(1,13)),
            "months":[summarize(f"{year}-{m:02d}",[m]) for m in range(1,13)],
            "seasons":[summarize(label,months) for label,months in
                       [("DJF",[1,2,12]),("MAM",[3,4,5]),("JJA",[6,7,8]),("SON",[9,10,11])]]}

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
    thermal=params.get("thermal",False)
    optimize=params.get("optimize",False) and period=="year"
    temperatures={}
    if thermal:
        try:weather=nasa.connect_read(nasa_path)
        except FileNotFoundError:weather=None
        if weather is not None:
            try:
                if dict(weather.execute("SELECT key,value FROM metadata")).get("site")!=meta.get("site"):
                    raise ValueError("CAMS and NASA site mismatch")
                temperatures=dict(weather.execute("SELECT stamp,temperature_c FROM weather WHERE stamp>=? AND stamp<?",(lo,hi)))
            finally:weather.close()
    model={1:{},2:{}}
    geometry=[]
    for row in records:
        t=row["stamp"]
        vectors=[sun_vector(t+offset,latitude,longitude) for offset in range(150,3600,300)]
        if optimize:geometry.append((row,vectors))
        for array in params["arrays"]:
            result=poa(row,vectors,array,params["albedo"])
            if result is not None:
                result.update(adjusted_energy(result,array,temperatures.get(t),thermal))
                model[array["slot"]][t]=result
    def bucket(a,b):
        expected=(b-a)//3600
        common=set(model[1])&set(model[2])
        arrays=[{"slot":slot,**poa_summary([r for t,r in model[slot].items() if a<=t<b],expected)} for slot in (1,2)]
        both=[t for t in common if a<=t<b]
        values=[model[slot][t]["scenario_kwh"] for t in both for slot in (1,2)]
        total=round(sum(values),6) if values and all(v is not None for v in values) else None
        adjusted=[t for t in both if all(model[slot][t]["adjusted_kwh"] is not None for slot in (1,2))]
        adjusted_total=round(sum(model[slot][t]["adjusted_kwh"] for t in adjusted for slot in (1,2)),6) if adjusted else None
        return {"arrays":arrays,"common_hours":len(both),"expected_hours":expected,
                "available_total_kwh":total,"total_kwh":total if len(both)==expected else None,
                "adjusted_common_hours":len(adjusted),"available_adjusted_total_kwh":adjusted_total,
                "adjusted_total_kwh":adjusted_total if len(adjusted)==expected else None}
    result={"state":"available" if records else "no_data","source":"CAMS Radiation Service v4.6",
            "model":"hourly_dni_uniform_daylight_isotropic_v1","scenario":params,
            "summary":bucket(lo,hi),"buckets":[{"start":nasa.iso(a),"end":nasa.iso(b),"label":label,**bucket(a,b)} for a,b,label in intervals]}
    if optimize:
        curves={}
        for array in params["arrays"]:
            az=array["azimuth"]
            if az not in curves:curves[az]=tilt_curve(geometry,day.year,az,params["albedo"])
        result["optimization"]=[{"slot":a["slot"],**curves[a["azimuth"]]} for a in params["arrays"]]
    return result

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("csv",type=Path)
    parser.add_argument("--sha256",required=True)
    parser.add_argument("--apply",action="store_true")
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
            publish(rows,meta)
        print("CAMS_IMPORT=COMPLETE NASA_WRITES=0 MYSQL_WRITES=0 MODBUS_COMMANDS=0")

if __name__=="__main__":
    main()
