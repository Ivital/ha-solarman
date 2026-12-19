#!/usr/bin/env python3
"""Release 53 SQL acceptance on the isolated MySQL 8.4 CI service.
Uses the actual new queries and compares with independently evaluated records.
Never connect to the production database."""
import json
import statistics
import sys
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
import pymysql
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone import app as module, core_blueprint as core_routes, battery_blueprint as battery_routes, parallel_blueprint as parallel_routes
OUT=Path(sys.argv[1]).resolve()
OUT.mkdir(parents=True,exist_ok=True)
db=pymysql.connect(host="127.0.0.1",port=3307,user="bench",password="rakurs-isolated-ci-only",
                   database="rakurs_bench",cursorclass=pymysql.cursors.DictCursor,autocommit=True,
                   read_timeout=30,write_timeout=30)
def query(sql,params=()):
    with db.cursor() as cur:
        cur.execute(sql,params)
        return list(cur.fetchall())
def execute(sql,params=()):
    with db.cursor() as cur:
        cur.execute(sql,params)
def many(sql,params):
    with db.cursor() as cur:
        cur.executemany(sql,params)
def timed(fn,n=7):
    values=[]
    for _ in range(n):
        t=time.perf_counter();fn();values.append((time.perf_counter()-t)*1000)
    return {"median_ms":statistics.median(values),"min_ms":min(values),"max_ms":max(values),"trials":n}
try:
    assert query("SELECT DATABASE() AS db")[0]["db"]=="rakurs_bench"
    execute("SET SESSION max_execution_time=10000")
    # Same composite key order as the installed archive. Include a field that
    # has no values, a valid zero, a NULL latest row, and a second device.
    execute("CREATE TABLE rakurs_modbus_fields(id BIGINT PRIMARY KEY,field_key VARCHAR(128),group_name VARCHAR(128),field_name VARCHAR(128),unit VARCHAR(20),registers_json TEXT)")
    execute("CREATE TABLE rakurs_modbus_field_samples(device_id BIGINT,field_id BIGINT,observed_at_utc DATETIME(6),value_decimal DECIMAL(18,6),value_text VARCHAR(128),quality VARCHAR(32),PRIMARY KEY(device_id,field_id,observed_at_utc)) ENGINE=InnoDB")
    many("INSERT INTO rakurs_modbus_fields VALUES(%s,%s,%s,%s,%s,%s)",[(i,"f"+str(i),"test","field "+str(i),"V","[]") for i in range(1,625)])
    base=datetime(2026,11,24)
    for d in (1,2):
        for first in range(1,624,40):
            batch=[(d,i,base+timedelta(minutes=n,microseconds=d),
                    None if i==1 and n==199 else 0 if i==2 and n==199 else d*100+i+n/100,
                    None,"unknown" if n==199 else "good")
                   for i in range(first,min(first+40,624)) for n in range(200)]
            many("INSERT INTO rakurs_modbus_field_samples VALUES(%s,%s,%s,%s,%s,%s)",batch)
    old_sql=("SELECT f.field_key,f.group_name,f.field_name,f.unit,f.registers_json,m.value_decimal,m.value_text,m.quality,m.observed_at_utc "
             "FROM rakurs_modbus_fields AS f LEFT JOIN (SELECT field_id,MAX(observed_at_utc) AS latest_at "
             "FROM rakurs_modbus_field_samples WHERE device_id=%s GROUP BY field_id) AS recent ON recent.field_id=f.id "
             "LEFT JOIN rakurs_modbus_field_samples AS m ON m.device_id=%s AND m.field_id=recent.field_id "
             "AND m.observed_at_utc=recent.latest_at ORDER BY f.id LIMIT 700")
    observed=[]
    def record(sql,params=()):
        observed.append((sql,params))
        return query(sql,params)
    def candidate():
        with patch.object(module,"parallel_selected_device",return_value={"id":1,"device_key":"fixture_deye_1"}),patch.object(module,"rows",side_effect=record):
            with module.app.test_request_context("/api/v1/parallel/modbus-fields"):
                return parallel_routes.parallel_device_modbus().get_json()["fields"]
    old=module.serialize(query(old_sql,(1,1)));new=candidate()
    assert old==new
    assert new[0]["value_decimal"] is None and Decimal(new[1]["value_decimal"])==0 and new[-1]["observed_at_utc"] is None
    actual_sql,actual_params=observed[-1]
    # The grouped latest query won the first measured comparison.
    assert "GROUP BY field_id" in actual_sql
    perf={"52":timed(lambda:query(old_sql,(1,1))),"53":timed(lambda:query(actual_sql,actual_params))}
    plans={"52":query("EXPLAIN FORMAT=JSON "+old_sql,(1,1)),"53":query("EXPLAIN FORMAT=JSON "+actual_sql,actual_params)}
    # Add exact energy counter boundary rows for Kyiv day/month tests.
    keys=module.ENERGY_COUNTERS
    ids={k:100+i for i,k in enumerate(keys)}
    many("INSERT INTO rakurs_signals VALUES(%s,%s,%s,%s)",[(ids[k],k,k,"kWh") for k in keys])
    bounds=module.profile_bounds(datetime(2026,11,25),"day")
    lo=bounds[0][0];hi=bounds[-1][1]
    rows=[]
    for d in (1,2):
        for key in keys:
            for n in range(289):
                stamp=lo+timedelta(minutes=n*5)
                if d==2 and key=="pv_energy_total" and n==0:continue
                val=Decimal(100)+Decimal(n)/Decimal(10)
                if key=="grid_export_total" and n==15:val=Decimal(1)
                if key=="battery_charge_total" and n==27:val=None
                rows.append((d,ids[key],stamp,val,"good"))
    many("INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,value_decimal,quality) VALUES(%s,%s,%s,%s,%s)",rows)
    with patch.object(module,"rows",side_effect=record):
        actual=module.profile_counter_rows(1,keys,bounds)
        other=module.profile_counter_rows(2,("pv_energy_total",),bounds)
        month_bounds=module.profile_bounds(datetime(2026,11,25),"month")
        monthly=module.profile_counter_rows(1,keys,month_bounds)
        year_bounds=module.profile_bounds(datetime(2026,11,25),"year")
        annual=module.profile_counter_rows(1,keys,year_bounds)
        anchor=module.device_archive_end
        with patch.object(module,"one",side_effect=lambda sql,params:query(sql,params)[0]):
            assert anchor(1)==query("SELECT MAX(observed_at_utc) AS stamp FROM rakurs_samples WHERE device_id=%s",(1,))[0]["stamp"]
    # V75 exact multiset parity on actual MySQL, including NULLs, half-open
    # boundaries, one/two devices, no data, and the cap/overflow sentinel.
    sample_devices=[{"id":1},{"id":2}]
    def normalized_samples(rows):
        return sorted(rows,key=lambda r:(r["t"],r["device_id"],r["signal_key"],r["unit"],str(r["v"])))
    with patch.object(module,"rows",side_effect=query):
        for selected in (sample_devices[:1],sample_devices):
            for start,end in ((lo,hi),(hi+timedelta(days=1),hi+timedelta(days=2))):
                variants=[module.analytics_sample_rows(selected,keys,start,end,**options)
                          for options in ({"legacy":True},{"v74":True},{})]
                assert all(normalized_samples(v)==normalized_samples(variants[0]) for v in variants)
                assert all(start<=r["t"]<end and r["device_id"] in {d["id"] for d in selected} for r in variants[-1])
                if start==lo:
                    assert any(r["v"] is None for r in variants[-1])
                else:
                    assert not variants[-1]
        for cap in (5,):
            with patch.object(module,"INVERTER_ANALYTICS_LIMIT",cap):
                for options in ({"legacy":True},{"v74":True},{}):
                    assert len(module.analytics_sample_rows(sample_devices,keys,lo,hi,**options))==cap+1
        exact=len(module.analytics_sample_rows(sample_devices,keys,lo,hi))
        with patch.object(module,"INVERTER_ANALYTICS_LIMIT",exact):
            assert normalized_samples(module.analytics_sample_rows(sample_devices,keys,lo,hi))==normalized_samples(module.analytics_sample_rows(sample_devices,keys,lo,hi,legacy=True))
    print("RAKURS_V75_MYSQL_SAMPLE_PARITY=PASS",flush=True)
    by={(r["bucket"],r["signal_key"]):r for r in actual}
    assert len(by)==24*len(keys)
    for i,(start,end,*_) in enumerate(bounds):
        for key in keys:
            result=module.profile_reading(by[i,key],start,end)
            if i==1 and key=="grid_export_total":
                assert result["status"]=="reset" and result["value"] is None
            elif i==2 and key=="battery_charge_total":
                assert result["status"]=="invalid" and result["value"] is None
            else:
                assert result["status"]=="full" and result["value"]==Decimal("1.2"),(i,key,result)
    r=module.profile_reading(other[0],bounds[0][0],bounds[0][1])
    # Do not depend on SQL output row order for the first bucket.
    r=module.profile_reading(next(x for x in other if x["bucket"]==0),bounds[0][0],bounds[0][1])
    assert r["status"]=="partial" and r["value"]==Decimal("1.1")
    daily=next(x for x in monthly if x["bucket"]==24 and x["signal_key"]=="pv_energy_total")
    assert module.profile_reading(daily,month_bounds[24][0],month_bounds[24][1])["value"]==Decimal("28.8")
    november=next(x for x in annual if x["bucket"]==10 and x["signal_key"]=="pv_energy_total")
    assert len(year_bounds)==12
    yearly_reading=module.profile_reading(november,year_bounds[10][0],year_bounds[10][1])
    assert yearly_reading["status"]=="partial" and yearly_reading["value"]==Decimal("28.8")
    # V76 calendar candidate: exact closed windows across 25h DST, gaps,
    # microseconds, boundary resets, NULL and a second device.
    fall=module.profile_bounds(datetime(2026,10,25),"month")
    dst=next(b for b in fall if (b[1]-b[0]).total_seconds()==90000)
    left,right=dst[:2]
    extra=[]
    for d in (1,2):
        for key in ("pv_energy_total","grid_export_total","battery_charge_total"):
            for i,t in enumerate((left-timedelta(microseconds=1),left,left+timedelta(microseconds=1),
                                  right-timedelta(microseconds=1),right,right+timedelta(microseconds=1))):
                if d==2 and i==1:continue
                val=None if key=="battery_charge_total" and i==2 else Decimal(0 if key=="grid_export_total" and i==1 else 100+i)
                extra.append((d,ids[key],t,val,"good"))
    many("INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,value_decimal,quality) VALUES(%s,%s,%s,%s,%s)",extra)
    with patch.object(module,"rows",side_effect=record):
        devices=[{"id":1,"slot_no":1,"device_key":"one"},{"id":2,"slot_no":2,"device_key":"two"}]
        for day in (datetime(2026,10,25),datetime(2026,11,25),datetime(2026,12,1)):
            windows=module.profile_bounds(day,"month")
            for requested in ([(1,keys),(2,("pv_energy_total",))],[(1,keys),(2,keys)],[(2,("pv_energy_total",))]):
                old=[dict(r,device_id=d) for d,ks in requested for r in module.profile_counter_rows(d,ks,windows)]
                new=module.calendar_counter_batch_rows(requested,windows)
                order=lambda r:(r["device_id"],r["bucket"],r["signal_key"],r["unit"])
                assert sorted(old,key=order)==sorted(new,key=order)
            old=module.build_energy_profile(day,"month",devices=devices,legacy_calendar=True)
            new=module.build_energy_profile(day,"month",devices=devices)
            assert old==new
    print("RAKURS_V76_CALENDAR_MYSQL_PARITY=PASS",flush=True)
    # Full-size BMS catalog: every supported module/cell key, near misses,
    # missing cells, latest NULL and zero, independent device and exact timestamp.
    bms_keys=[f"bms_{m}_cell_{c}_voltage" for m in range(1,21) for c in range(1,65)]
    noise=["bms_0_cell_1_voltage","bms_21_cell_1_voltage","bms_1_cell_65_voltage",
           "bms_01_cell_1_voltage","bms_1_cell_01_voltage","BMS_1_cell_1_voltage_extra",
           "bmsX1_cell_1_voltage"]+[f"other_fixture_{i}" for i in range(4000)]
    bms_ids={k:100000+i for i,k in enumerate(bms_keys+noise)}
    many("INSERT INTO rakurs_signals VALUES(%s,%s,%s,%s)",[(i,k,k,"V") for k,i in bms_ids.items()])
    for first in range(0, len(bms_keys)-1, 80):
        batch=[(d,bms_ids[k],base+timedelta(minutes=n,microseconds=d),
                None if k==bms_keys[0] and n==47 else 0 if k==bms_keys[1] and n==47 else Decimal("3.2")+Decimal(d)/100,
                "unknown" if k==bms_keys[0] and n==47 else "good")
               for d in (1,2) for k in bms_keys[first:min(first+80,len(bms_keys)-1)] for n in range(48)]
        many("INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,value_decimal,quality) VALUES(%s,%s,%s,%s,%s)",batch)
    many("INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,value_decimal,quality) VALUES(%s,%s,%s,%s,%s)",
         [(1,bms_ids[k],base,Decimal("99"),"good") for k in noise[:7]])
    def bms_candidate(device):
        with patch.object(module,"selected_overview_device_id",return_value=device),patch.object(module,"rows",side_effect=record):
            with module.app.test_request_context("/api/v1/bms/cells"):
                return battery_routes.bms_cells().get_json()["values"]
    first_bms_read=len(observed)
    bms=bms_candidate(1)
    bms_reads=observed[first_bms_read:]
    assert len(bms_reads)==41  # catalog plus 40 batches of 32 exact-key lookups
    bms_sql=("SELECT s.signal_key,s.unit,m.value_decimal,m.quality,m.observed_at_utc "
             "FROM rakurs_signals s STRAIGHT_JOIN rakurs_samples m ON m.signal_id=s.id "
             "AND m.device_id=%s AND m.observed_at_utc=(SELECT mx.observed_at_utc "
             "FROM rakurs_samples mx WHERE mx.device_id=%s AND mx.signal_id=s.id "
             "ORDER BY mx.observed_at_utc DESC LIMIT 1) "
             "WHERE s.signal_key LIKE %s ESCAPE '!' AND REGEXP_LIKE(s.signal_key,%s,'c') "
             "ORDER BY s.signal_key LIMIT 1280")
    pattern=r"^bms_([1-9]|1[0-9]|20)_cell_([1-9]|[1-5][0-9]|6[0-4])_voltage$"
    bms_params=(1,1,"bms!_%",pattern)
    baseline_bms_sql=bms_sql.replace("s.signal_key LIKE %s ESCAPE '!' AND ","")
    baseline_bms_params=(1,1,pattern)
    assert bms=={r["signal_key"]:module.serialize(r) for r in query(baseline_bms_sql,baseline_bms_params)}
    assert set(bms)==set(bms_keys[:-1])
    assert bms[bms_keys[0]]["value_decimal"] is None and Decimal(bms[bms_keys[1]]["value_decimal"])==0
    assert Decimal(bms_candidate(2)[bms_keys[2]]["value_decimal"])==Decimal("3.22")
    bms_perf={"53":timed(lambda:query(baseline_bms_sql,baseline_bms_params)),
              "54":timed(lambda:query(bms_sql,bms_params)),
              "166":timed(lambda:[query(sql,args) for sql,args in bms_reads])}
    bms_plans={"53":query("EXPLAIN FORMAT=JSON "+baseline_bms_sql,baseline_bms_params),
               "54":query("EXPLAIN FORMAT=JSON "+bms_sql,bms_params),
               "166":[query("EXPLAIN FORMAT=JSON "+sql,args) for sql,args in bms_reads[:2]]}
    # Real calendar year at a five-minute cadence for one counter. Keep the
    # one-day reset/null tests above; this separately exercises the annual scan.
    full_year=module.profile_bounds(datetime(2025,7,1),"year")
    first_at,last_at=full_year[0][0],full_year[-1][1]
    intervals=int((last_at-first_at).total_seconds()/300)
    for first in range(0,intervals+1,4000):
        many("INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,value_decimal,quality) VALUES(%s,%s,%s,%s,%s)",
             [(1,ids["pv_energy_total"],first_at+timedelta(minutes=5*n),
               Decimal(100)+Decimal(n)/10,"good") for n in range(first,min(first+4000,intervals+1))])
    def annual_candidate():
        with patch.object(module,"rows",side_effect=record):
            return module.profile_counter_rows(1,("pv_energy_total",),full_year)
    full_rows=annual_candidate()
    assert len(full_rows)==12
    by_bucket={r["bucket"]:r for r in full_rows}
    for i,(start,end,*_) in enumerate(full_year):
        result=module.profile_reading(by_bucket[i],start,end)
        assert result["status"]=="full"
        assert result["value"]==Decimal(int((end-start).total_seconds()/300))/10
    annual_sql,annual_params=observed[-1]
    annual_perf=timed(annual_candidate,n=3)
    annual_plan=query("EXPLAIN FORMAT=JSON "+annual_sql,annual_params)
    # Compare the old daily N+1 reads with one batch. Use autumn DST,
    # midnight, microsecond boundaries, empty days, NULL and a valid zero.
    from zoneinfo import ZoneInfo
    from datetime import timezone
    zone=ZoneInfo("Europe/Kyiv")
    def utc_midnight(day):
        return day.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
    existing=query("SELECT id FROM rakurs_signals WHERE signal_key='pv_energy_today'")
    if existing:
        solar_id=existing[0]["id"]
    else:
        solar_id=900001
        execute("INSERT INTO rakurs_signals VALUES(%s,%s,%s,%s)",(solar_id,"pv_energy_today","PV today","kWh"))
    start=utc_midnight(datetime(2025,10,24))+timedelta(hours=2,microseconds=9)
    end=utc_midnight(datetime(2025,11,24))+timedelta(hours=2,microseconds=9)
    # Exactly 31 elapsed days (fall DST adds one hour to calendar days).
    end=min(end,start+timedelta(days=31))
    solar_rows=[]
    for i in range(32):
        day=datetime(2025,10,24)+timedelta(days=i)
        midnight=utc_midnight(day)
        if i==4:continue
        for d in (1,2):
            for h,v in [(0,Decimal(99)),(2,Decimal(10+d)),(12,Decimal(0) if i==3 else Decimal(i+d)),(13,None)]:
                solar_rows.append((d,solar_id,midnight+timedelta(hours=h,microseconds=9),v,"good"))
    many("INSERT INTO rakurs_samples(device_id,signal_id,observed_at_utc,value_decimal,quality) VALUES(%s,%s,%s,%s,%s)",solar_rows)
    def legacy_daily(device):
        out=[]
        local=start.replace(tzinfo=timezone.utc).astimezone(zone).replace(hour=0,minute=0,second=0,microsecond=0)
        while local.astimezone(timezone.utc).replace(tzinfo=None)<=end:
            following=local+timedelta(days=1)
            lo=max(start,local.astimezone(timezone.utc).replace(tzinfo=None))
            hi=following.astimezone(timezone.utc).replace(tzinfo=None)
            found=query("SELECT m.value_decimal AS value FROM rakurs_samples m JOIN rakurs_signals s ON s.id=m.signal_id "
                        "WHERE m.device_id=%s AND s.signal_key='pv_energy_today' AND m.value_decimal IS NOT NULL "
                        "AND m.observed_at_utc >= %s AND m.observed_at_utc < %s AND m.observed_at_utc <= %s "
                        "ORDER BY m.observed_at_utc DESC LIMIT 1",(device,lo,hi,end))
            if found:out.append({"day":local.date().isoformat(),"value":found[0]["value"]})
            local=following
        return out
    def batch_daily(device):
        with patch.object(module,"rows",side_effect=record):
            return module.daily_pv_readings(device,start,end)
    baseline=legacy_daily(1)
    before_calls=len(observed)
    assert batch_daily(1)==baseline
    assert len(observed)==before_calls+1
    daily_sql,daily_params=observed[-1]
    assert batch_daily(2)==legacy_daily(2)
    assert any(r["value"]==0 for r in baseline)
    assert not any(r["day"]=="2025-10-28" for r in baseline)
    daily_perf={"53":timed(lambda:legacy_daily(1)),"54":timed(lambda:batch_daily(1))}
    daily_plan=query("EXPLAIN FORMAT=JSON "+daily_sql,daily_params)
    # Inventory queries must match the production schema, including the
    # secondary signal/time index and the foreign-key relationship.
    execute("ALTER TABLE rakurs_samples ADD INDEX idx_bench_signal_time(signal_id,observed_at_utc)")
    old_inventory="SELECT COUNT(DISTINCT signal_id) AS n FROM rakurs_samples"
    old_signals=("SELECT DISTINCT s.signal_key,s.label_uk,s.unit FROM rakurs_signals AS s "
                 "JOIN rakurs_samples AS m ON m.signal_id=s.id ORDER BY s.label_uk LIMIT 500")
    with patch.object(module,"one",side_effect=lambda sql,params=():record(sql,params)[0] if "COUNT(DISTINCT signal_id)" in sql else None):
        _,count,_=module.status_inventory()
    count_sql,count_params=observed[-1]
    assert count==query(old_inventory)[0]
    # Compare the full ordered catalog without LIMIT so equal-label ties
    # cannot accidentally invalidate the parity assertion.
    with patch.object(module,"rows",side_effect=record):
        with module.app.test_request_context("/api/v1/signals"):
            core_routes.signals()
    signal_sql,signal_params=observed[-1]
    with patch.object(module,"rows",side_effect=query):
        assert module.signal_catalog_rows()==module.signal_catalog_rows(legacy=True)
    print("RAKURS_V76_SIGNAL_MYSQL_PARITY=PASS",flush=True)
    def full_catalog(sql,params=()):
        return sorted(query(sql.replace(" LIMIT 500",""),params),key=lambda r:r["signal_key"])
    assert full_catalog(old_signals)==full_catalog(signal_sql,signal_params)
    rejected_inventory="SELECT COUNT(*) AS n FROM rakurs_signals s WHERE EXISTS (SELECT 1 FROM rakurs_samples m WHERE m.signal_id=s.id)"
    rejected_signals="SELECT s.signal_key,s.label_uk,s.unit FROM rakurs_signals AS s WHERE EXISTS (SELECT 1 FROM rakurs_samples AS m WHERE m.signal_id=s.id) ORDER BY s.label_uk LIMIT 500"
    assert count==query(rejected_inventory)[0]
    assert full_catalog(old_signals)==full_catalog(rejected_signals)
    inventory_perf={"retained":timed(lambda:query(count_sql,count_params)),"rejected_exists":timed(lambda:query(rejected_inventory))}
    signals_perf={"retained":timed(lambda:query(signal_sql,signal_params)),"rejected_exists":timed(lambda:query(rejected_signals))}
    inventory_plan=query("EXPLAIN FORMAT=JSON "+count_sql,count_params)
    report={"inventory_exact_parity":True,"signal_catalog_exact_parity":True,
            "inventory_timings":inventory_perf,"signal_catalog_timings":signals_perf,
            "inventory_explain":inventory_plan,"daily_pv_exact_parity":True,"daily_pv_batch_sql_calls":1,
            "daily_pv_timings":daily_perf,"daily_pv_explain":daily_plan,
            "bms_exact_parity":True,"bms_cells":len(bms),"bms_samples":2*1279*48,
            "bms_timings":bms_perf,"bms_explain":bms_plans,
            "annual_full_year_samples":intervals+1,"annual_full_year_parity":True,
            "annual_full_year_timings":annual_perf,"annual_full_year_explain":annual_plan,
            "year_buckets":len(year_bounds),"annual_counter_parity":True,"modbus_fields":len(new),"modbus_samples":249200,"exact_modbus_parity":True,"modbus_timings":perf,
            "modbus_plan":"retained_grouped_latest_after_benchmark_regression",
            "calendar_counter_parity":True,"day_buckets":len(bounds),"month_buckets":len(month_bounds),
            "reset_null_partial_covered":True,"explain":plans}
    (OUT/"sql-release53.json").write_text(json.dumps(report,indent=2,default=str))
    print("RAKURS_53_SQL_COMPARISON="+json.dumps({k:v for k,v in report.items() if k not in {"explain","bms_explain","annual_full_year_explain","daily_pv_explain","inventory_explain"}}),flush=True)
finally:
    db.close()
