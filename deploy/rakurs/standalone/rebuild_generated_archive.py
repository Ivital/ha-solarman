#!/usr/bin/env python3
"""Transactional rebuild of synthetic Deye archive; never touches real samples."""
from __future__ import annotations
import argparse, gzip, hashlib, getpass, math, os, tempfile
from time import monotonic
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo

TZ=ZoneInfo("Europe/Kyiv")
DEVICES=("deye_inverter_1","deye_inverter_2")
SOURCE="rakurs_consistent_generated_v3"
# Azimuth clockwise from geographic north, tilt from horizontal.
ARRAY_AZIMUTH=220.0
WINTER_TILT_ASSUMED=60.0
TABLES=(("rakurs_samples","signal_id"),("rakurs_modbus_field_samples","field_id"))
COUNTERS=("pv_energy","load_energy","grid_import","grid_export","battery_charge","battery_discharge")
CAP=40000
FIELD_MAP={
117:"bms_soc",118:"bms_voltage",119:"bms_current",126:"battery_charge_today",127:"battery_discharge_today",
128:"battery_charge_total",129:"battery_discharge_total",130:"battery_cycles_today",131:"battery_cycles_total",
132:"grid_import_today",133:"grid_export_today",134:"grid_import_total",135:"grid_export_total",
136:"load_energy_today",137:"load_energy_total",138:"generator_energy_today",139:"generator_energy_total",
140:"pv_energy_today",141:"pv_energy_total",142:"total_losses_today",143:"total_losses",
144:"dc_temperature",145:"inverter_temperature",153:"battery_temperature",154:"battery_voltage",
155:"battery_soc",156:"battery_power",157:"battery_soh",159:"battery_state",160:"battery_current",
161:"battery_corrected_capacity",162:"grid_l1_voltage",163:"grid_l2_voltage",164:"grid_l3_voltage",
165:"ct1_power",166:"ct2_power",167:"ct3_power",168:"grid_power",169:"grid_frequency",
170:"ct1_current",171:"ct2_current",172:"ct3_current",176:"external_ct1_power",
177:"external_ct2_power",178:"external_ct3_power",179:"grid_power",180:"grid_power_factor",
181:"grid_l1_power",182:"grid_l2_power",183:"grid_l3_power",184:"grid_power",185:"output_l1_voltage",
186:"output_l2_voltage",187:"output_l3_voltage",188:"output_l1_current",189:"output_l2_current",
190:"output_l3_current",191:"output_l1_power",192:"output_l2_power",193:"output_l3_power",
194:"output_power",195:"power_losses",196:"output_frequency",197:"ups_l1_power",198:"ups_l2_power",
199:"ups_l3_power",200:"ups_power",201:"load_l1_voltage",202:"load_l2_voltage",203:"load_l3_voltage",
204:"load_l1_power",205:"load_l2_power",206:"load_l3_power",207:"load_power",
208:"load_consumption_l1_power",209:"load_consumption_l2_power",210:"load_consumption_l3_power",
211:"load_consumption_power",212:"load_frequency",220:"pv_power",221:"pv1_power",222:"pv2_power",
225:"pv1_voltage",226:"pv1_current",227:"pv2_voltage",228:"pv2_current"}

def even(x): return 2*round(x/2)
def kw(w): return D(w)/1000
def q(x): return D(x).quantize(D("0.000001"))
def phases(w):
    a=w//3
    return (a,a,w-2*a)

def solar_vector(t,lat=47.899333,lon=33.357694):
    """Approximate east/north/up unit vector, UTC input; no measured weather."""
    if t.tzinfo is not None:t=t.astimezone(timezone.utc)
    day=t.timetuple().tm_yday
    hour=t.hour+t.minute/60
    g=2*math.pi/365.25*(day-1+(hour-12)/24)
    eq=229.18*(0.000075+0.001868*math.cos(g)-0.032077*math.sin(g)-0.014615*math.cos(2*g)-0.040849*math.sin(2*g))
    decl=0.006918-0.399912*math.cos(g)+0.070257*math.sin(g)-0.006758*math.cos(2*g)+0.000907*math.sin(2*g)-0.002697*math.cos(3*g)+0.00148*math.sin(3*g)
    angle=math.radians((hour*60+eq+4*lon)/4-180)
    phi=math.radians(lat)
    east=-math.cos(decl)*math.sin(angle)
    north=math.cos(phi)*math.sin(decl)-math.sin(phi)*math.cos(decl)*math.cos(angle)
    up=math.sin(phi)*math.sin(decl)+math.cos(phi)*math.cos(decl)*math.cos(angle)
    return east,north,up

def solar_elevation(t):
    return math.asin(max(-1,min(1,solar_vector(t)[2])))

def plane_irradiance(t,tilt=WINTER_TILT_ASSUMED,azimuth=ARRAY_AZIMUTH):
    """Dimensionless synthetic plane-of-array proxy, not measured W/m²."""
    east,north,up=solar_vector(t)
    if up<=0:return 0.0
    beta,az=math.radians(tilt),math.radians(azimuth)
    incidence=max(0,east*math.sin(beta)*math.sin(az)+north*math.sin(beta)*math.cos(az)+up*math.cos(beta))
    # Atmospheric attenuation, isotropic diffuse and ground reflection.
    direct=math.exp(-0.18*(1/max(up,0.03)-1))
    diffuse=0.18*up
    sky=diffuse*(1+math.cos(beta))/2
    ground=0.2*(direct*up+diffuse)*(1-math.cos(beta))/2
    return min(1.2,direct*incidence+sky+ground)

def frames(end,tilt=WINTER_TILT_ASSUMED):
    t=datetime(end.astimezone(TZ).year-1,1,1,tzinfo=TZ).astimezone(timezone.utc)
    totals=[dict.fromkeys(COUNTERS,0) for _ in DEVICES]
    opening=[dict(x) for x in totals]
    previous_day=None
    stored=24000
    while t<=end:
        local=t.astimezone(TZ)
        if local.date()!=previous_day:
            opening=[dict(x) for x in totals]
            previous_day=local.date()
        h=local.hour+local.minute/60
        sun=plane_irradiance(t,tilt=tilt)
        cloud=0.76+0.19*math.sin(local.toordinal()*1.73)+0.05*math.cos(h*2+local.toordinal())
        pv=[even(12000*sun*cloud),even(12500*sun*cloud*(0.96+0.04*math.sin(h)))]
        load=even(4800+950*math.cos((h-19)*math.pi/12)+520*math.sin(h*math.pi/6)+280*math.sin(local.toordinal()*2.13))
        surplus=sum(pv)-load
        battery=-min(surplus,6000,2*(38000-stored)) if surplus>=0 else min(-surplus,6000,2*(stored-8000))
        # Synthetic night reserve policy: replenish to 45–60% on varying days.
        # Charging is supplied by grid and remains in the cumulative balance.
        reserve=18000+2000*(local.toordinal()%4)
        if 2<=h<5:
            # Hold the reserve once reached; avoid charge/discharge oscillation.
            if stored<reserve:battery=-min(4000,2*(reserve-stored))
            elif battery>0:battery=0
        grid=load-sum(pv)-battery
        out=[pv[0]+battery//2,pv[1]+battery-battery//2]
        assert sum(pv)+battery+grid==load and sum(out)+grid==load
        assert all(w%2==0 for w in (*pv,load,battery,grid))
        dense=t>=end-timedelta(days=35)
        full=t>=end-timedelta(days=8)
        if dense or (local.hour==0 and local.minute==0):
            vals=[]
            for i in range(2):
                v={"pv_power":kw(pv[i]),"load_power":kw(load),"battery_power":kw(battery),
                   "grid_power":kw(grid),"output_power":kw(out[i]),"battery_soc":D(stored)*100/CAP,
                   "battery_voltage":D("51.2"),"battery_soh":D(96),"battery_capacity":D("781.25"),
                   "battery_corrected_capacity":D(750),"battery_temperature":D("26.4"),
                   "battery_state":D(1 if battery>0 else 2 if battery<0 else 0),
                   "grid_status":D(1),"grid_frequency":D(50),"grid_power_factor":D(1),
                   "load_frequency":D(50),"output_frequency":D(50),"power_losses":D(0),
                   "total_losses_today":D(0),"total_losses":D(0),"generator_power":D(0),
                   "generator_energy_today":D(0),"generator_energy_total":D(0),"generator_status":D(0),
                   "inverter_temperature":q(31+abs(out[i])/1500),"dc_temperature":q(28+pv[i]/2000),
                   "battery_alarm":D(0),"battery_fault":D(0)}
                v["battery_current"]=q(D(battery)/v["battery_voltage"])
                for a,b in (("bms_soc","battery_soc"),("bms_voltage","battery_voltage"),("bms_current","battery_current")):
                    v[a]=v[b]
                for name,watts in (("grid",grid),("load",load),("output",out[i])):
                    for n,w in enumerate(phases(watts),1):
                        v[f"{name}_l{n}_power"]=kw(w)
                        v[f"{name}_l{n}_voltage"]=D(230)
                        if name=="output":v[f"output_l{n}_current"]=q(D(w)/230)
                        if name=="grid":
                            v[f"ct{n}_power"]=kw(w)
                            v[f"external_ct{n}_power"]=kw(w)
                            v[f"ct{n}_current"]=q(D(w)/230)
                        if name=="load":
                            v[f"load_consumption_l{n}_power"]=kw(w)
                            v[f"ups_l{n}_power"]=kw(w)
                        v[f"generator_l{n}_power"]=D(0)
                        v[f"generator_l{n}_voltage"]=D(0)
                v["load_consumption_power"]=v["ups_power"]=v["load_power"]
                for n,w in enumerate((pv[i]//2,pv[i]-pv[i]//2),1):
                    v[f"pv{n}_power"]=kw(w)
                    v[f"pv{n}_voltage"]=D(320) if w else D(0)
                    v[f"pv{n}_current"]=q(D(w)/320) if w else D(0)
                for k in COUNTERS:
                    v[k+"_total"]=kw(totals[i][k])
                    v[k+"_today"]=kw(totals[i][k]-opening[i][k])
                v["battery_cycles_total"]=q(D(totals[i]["battery_discharge"])/CAP)
                v["battery_cycles_today"]=q(D(totals[i]["battery_discharge"]-opening[i]["battery_discharge"])/CAP)
                vals.append(v)
            yield t.replace(tzinfo=None),vals,full
        stored-=battery//2
        assert 8000<=stored<=38000
        for i in range(2):
            for k,w in zip(COUNTERS,(pv[i],load,max(grid,0),max(-grid,0),max(-battery,0),max(battery,0))):
                totals[i][k]+=w//2
        t+=timedelta(minutes=30)

def validate(items):
    previous=None
    for t,vs,full in items:
        a,b=vs
        assert a["pv_power"]+b["pv_power"]+a["battery_power"]+a["grid_power"]==a["load_power"]
        assert a["output_power"]+b["output_power"]+a["grid_power"]==a["load_power"]
        for k in ("battery_soc","battery_power","load_power","grid_power",*(k+"_total" for k in COUNTERS[1:])):
            assert a[k]==b[k]
        for i,v in enumerate(vs):
            assert 20<=v["battery_soc"]<=95
            if previous:
                for k in COUNTERS:assert v[k+"_total"]>=previous[i][k+"_total"]
        previous=vs
    assert items and items[-1][2]
    assert all(v["pv_power"]==0 for t,vs,_ in items if solar_elevation(t)<0 for v in vs)
    assert max(v["battery_soc"] for _,vs,_ in items for v in vs)>=45

def backup(db,ids):
    from pymysql.cursors import SSCursor
    directory=Path(tempfile.mkdtemp(prefix="rakurs-generated-",dir="/var/backups"))
    path=directory/"original-samples.sql.gz"
    with gzip.open(path,"wt",encoding="utf-8") as f:
        f.write("-- Original synthetic rows. Restore only after reviewed scoped cleanup.\nSTART TRANSACTION;\n")
        for table,_ in TABLES:
            with db.cursor(SSCursor) as c:
                c.execute(f"SELECT * FROM {table} WHERE device_id IN (%s,%s)",ids)
                cols=",".join(chr(96)+x[0]+chr(96) for x in c.description)
                prefix=f"INSERT INTO {table} ({cols}) VALUES "
                while True:
                    rows=c.fetchmany(500)
                    if not rows:break
                    placeholders="("+",".join(["%s"]*len(rows[0]))+")"
                    f.write(prefix+",".join(c.mogrify(placeholders,r) for r in rows)+";\n")
        f.write("COMMIT;\n")
    with path.open("rb") as f:
        os.fsync(f.fileno())
        digest=hashlib.file_digest(f,"sha256").hexdigest()
    print("BACKUP="+str(path),"SHA256="+digest,flush=True)

def apply(items,allow_legacy):
    from .mysql_transport import mysql_connect
    if not os.environ.get("RAKURS_MYSQL_CA_FILE") and not allow_legacy:
        raise RuntimeError("Configure trusted CA, or explicitly allow existing private LAN transport.")
    if os.environ.get("RAKURS_MYSQL_CA_FILE"):os.environ["RAKURS_MYSQL_REQUIRE_TLS"]="1"
    print("Transport:", "verified TLS" if os.environ.get("RAKURS_MYSQL_CA_FILE") else "existing private LAN; no TLS")
    password=getpass.getpass("MySQL Ivital password (hidden): ")
    db=mysql_connect(host="192.168.5.30",port=3306,database="rakurs",user="Ivital",password=password,
                     autocommit=False,charset="utf8mb4",connect_timeout=8,read_timeout=180,write_timeout=180)
    del password
    try:
        with db.cursor() as c:
            c.execute("SELECT DATABASE()")
            if c.fetchone()[0]!="rakurs":raise RuntimeError("Wrong schema")
            c.execute("SELECT TABLE_NAME,ENGINE FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN ('rakurs_samples','rakurs_modbus_field_samples','rakurs_poll_settings')")
            if dict(c.fetchall())!={"rakurs_samples":"InnoDB","rakurs_modbus_field_samples":"InnoDB","rakurs_poll_settings":"InnoDB"}:raise RuntimeError("Transactional tables required")
            c.execute("SELECT enabled FROM rakurs_poll_settings WHERE id=1 FOR UPDATE")
            if c.fetchone()!=(0,):raise RuntimeError("Collector must be disabled")
            c.execute("SELECT device_key,id FROM rakurs_devices WHERE device_key IN (%s,%s)",DEVICES)
            found=dict(c.fetchall())
            if set(found)!=set(DEVICES):raise RuntimeError("Both existing Deye devices required")
            ids=tuple(found[k] for k in DEVICES)
            c.execute("SELECT id,signal_key,unit FROM rakurs_signals")
            signals=c.fetchall()
            c.execute("SELECT id,field_key,unit FROM rakurs_modbus_fields")
            fields=c.fetchall()
            if len(signals)!=316 or len(fields)!=624:raise RuntimeError("Unexpected catalog counts")
            templates,before={},{}
            for table,col in TABLES:
                c.execute(f"SELECT COUNT(*) FROM {table} WHERE device_id IN (%s,%s) AND (quality IS NULL OR quality NOT IN ('generated','simulated'))",ids)
                if c.fetchone()[0]:raise RuntimeError("STOP: non-synthetic records present; no changes")
                c.execute(f"SELECT COUNT(*) FROM {table} WHERE device_id IN (%s,%s)",ids)
                before[table]=c.fetchone()[0]
                valcols="m.value_decimal,m.value_text" if col=="field_id" else "m.value_decimal,NULL"
                c.execute(f"SELECT m.device_id,m.{col},{valcols} FROM {table} m JOIN (SELECT device_id,{col},MAX(observed_at_utc) t FROM {table} WHERE device_id IN (%s,%s) GROUP BY device_id,{col}) latest ON latest.device_id=m.device_id AND latest.{col}=m.{col} AND latest.t=m.observed_at_utc",ids)
                templates[table]={(d,k):(v,s) for d,k,v,s in c.fetchall()}
                if len(templates[table])!=2*(316 if col=="signal_id" else 624):raise RuntimeError("Missing field templates: "+table)
            print("ORIGINAL_ROWS",before,flush=True)
            print("BACKUP_START",flush=True)
            backup(db,ids)
            print("DELETE_START",flush=True)
            for table,_ in TABLES:
                c.execute(f"DELETE FROM {table} WHERE device_id IN (%s,%s) AND quality IN ('generated','simulated')",ids)
                if c.rowcount!=before[table]:raise RuntimeError("Concurrent change; rollback")
                print("DELETED",table,c.rowcount,flush=True)
            now=datetime.now(timezone.utc).replace(tzinfo=None)
            sql1="INSERT INTO rakurs_samples (device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,raw_value,quality,ingest_source) VALUES (%s,%s,%s,%s,%s,NULL,'generated',%s)"
            sql2="INSERT INTO rakurs_modbus_field_samples (device_id,field_id,observed_at_utc,received_at_utc,value_decimal,value_text,raw_registers_json,quality,ingest_source) VALUES (%s,%s,%s,%s,%s,%s,NULL,'generated',%s)"
            buf1,buf2=[],[]
            counts=[0,0]
            expected_ui=sum(sum(1 for _,key,_ in signals if full or key in v) for _,vs,full in items for v in vs)
            expected_modbus=sum(2*len(fields) for _,_,full in items if full)
            expected=expected_ui+expected_modbus
            started=last_report=monotonic()
            print("INSERT_START",expected_ui,expected_modbus,flush=True)
            def flush(force=False):
                nonlocal last_report
                for i,(buf,sql) in enumerate(((buf1,sql1),(buf2,sql2))):
                    if buf and (force or len(buf)>=2000):
                        c.executemany(sql,buf)
                        if c.rowcount!=len(buf):raise RuntimeError("Insert count mismatch")
                        counts[i]+=len(buf)
                        buf.clear()
                stamp=monotonic()
                if force or stamp-last_report>=15:
                    done=sum(counts);elapsed=max(stamp-started,0.001)
                    print(f"INSERT_PROGRESS={100*done/expected:.1f}% ROWS={done}/{expected} RATE={done/elapsed:.0f}/s",flush=True)
                    last_report=stamp
            for t,vs,full in items:
                for i,d in enumerate(ids):
                    v=vs[i]
                    for sid,key,unit in signals:
                        if key not in v and not full:continue
                        value=v[key] if key in v else templates["rakurs_samples"][(d,sid)][0]
                        buf1.append((d,sid,t,now,value,SOURCE))
                    if full:
                        for fid,key,unit in fields:
                            number=int(key[3:]) if key.startswith("p3_") and key[3:].isdigit() else -1
                            alias=FIELD_MAP.get(number)
                            value,txt=templates["rakurs_modbus_field_samples"][(d,fid)]
                            if alias in v:
                                value=v[alias]
                                if unit=="W":value*=1000
                                if number==180:value*=100
                                txt=None
                            elif number==158:value,txt=D(CAP)/1000,None
                            elif number in (223,224,229,230,231,232,233,234,235,236,237,238,239,240,241,242,243,244):value,txt=D(0),None
                            buf2.append((d,fid,t,now,value,txt,SOURCE))
                flush()
            flush(True)
            if counts!=[expected_ui,expected_modbus]:raise RuntimeError("Planned count mismatch")
            print("VERIFY_START",flush=True)
            for i,(table,col) in enumerate(TABLES):
                c.execute(f"SELECT COUNT(*) FROM {table} WHERE device_id IN (%s,%s) AND quality='generated' AND ingest_source=%s",ids+(SOURCE,))
                if c.fetchone()[0]!=counts[i]:raise RuntimeError("Final count mismatch")
                c.execute(f"SELECT device_id,COUNT(*) FROM {table} WHERE device_id IN (%s,%s) AND observed_at_utc=%s GROUP BY device_id",ids+(items[-1][0],))
                if dict(c.fetchall())!={d:316 if i==0 else 624 for d in ids}:raise RuntimeError("Latest frame incomplete")
            print("INSERTED_UI",counts[0],"INSERTED_MODBUS",counts[1],flush=True)
        print("COMMIT_START",flush=True)
        db.commit()
        print("RAKURS_GENERATED_ARCHIVE=COMMITTED")
    except BaseException:
        db.rollback()
        print("RAKURS_GENERATED_ARCHIVE=ROLLED_BACK")
        raise
    finally:
        db.close()

def main():
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    modes=p.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check",action="store_true")
    modes.add_argument("--apply",action="store_true")
    p.add_argument("--allow-legacy-lan",action="store_true")
    p.add_argument("--tilt-deg",type=float,default=WINTER_TILT_ASSUMED,help="Panel tilt from horizontal; default 60 degrees is an assumption")
    a=p.parse_args()
    if a.apply:
        p.error("Production archive accepts physical telemetry only; synthetic write mode retired")
    if not math.isfinite(a.tilt_deg) or not 0<=a.tilt_deg<=90:p.error("--tilt-deg must be between 0 and 90")
    # Geometry regression: southwest favors the afternoon; night stays zero.
    morning=datetime(2026,12,21,8,tzinfo=timezone.utc)
    afternoon=datetime(2026,12,21,12,tzinfo=timezone.utc)
    assert plane_irradiance(afternoon,60,220)>plane_irradiance(morning,60,220)
    assert plane_irradiance(datetime(2026,12,21,0,tzinfo=timezone.utc))==0
    assert abs(plane_irradiance(morning,0,220)-plane_irradiance(morning,0,140))<1e-12
    print("SOLAR_GEOMETRY=PASS AZIMUTH_NORTH_CW=220 TILT_DEG="+str(a.tilt_deg))
    now=datetime.now(timezone.utc)
    end=now.replace(minute=now.minute//30*30,second=0,microsecond=0)
    items=list(frames(end,a.tilt_deg))
    validate(items)
    print("FIRST_UTC",items[0][0],"LAST_UTC",items[-1][0])
    print("ARCHIVE_FRAMES",len(items),"FULL_FRAMES",sum(x[2] for x in items))
    print("MODEL_BALANCE_AND_MONOTONIC_COUNTERS=PASS")
    print("ASSUMPTION: synthetic plane-of-array irradiance proxy; confirmed azimuth 220 degrees; default winter tilt 60 degrees assumed; nominal PV capacity unverified; 40 kWh lossless battery; modeled night grid charging to 45–60%; unmapped field templates")
    if a.check:
        print("MYSQL_WRITES=0")
        return
    apply(items,a.allow_legacy_lan)

if __name__=="__main__":main()
