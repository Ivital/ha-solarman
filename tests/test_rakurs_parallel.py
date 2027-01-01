"""Read-only parallel Deye contract, no fabricated master/slave or energy."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import app as module
from standalone.parallel_support import MODEL, describe_topology, verified_pv_sum


class ParallelPureTests(unittest.TestCase):
    def test_physical_field_projection_is_read_only_and_not_a_site_total(self):
        stamp=datetime(2026,12,4,21,40)
        devices=[dict(id=1,kind="inverter",member_verified=1,transport_verified=1),
                 dict(id=2,kind="inverter",member_verified=0,transport_verified=1)]
        source=dict(device_key="physical_1",field_key="p3_0211",unit="W",
                    value_decimal=Decimal("1139"),quality="good",observed_at_utc=stamp,
                    ingest_source="rakurs_verified_decoder")
        with patch.object(module,"rows",side_effect=[[dict(id=211,field_key="p3_0211",device_id=1)],[source]]) as read:
            result=module.physical_field_reports(devices)
        self.assertEqual(read.call_count,2)
        catalog=read.call_args_list[0].args[0]
        self.assertIn("b.enabled=1",catalog)
        self.assertEqual(read.call_args.args[1],(1,211))
        sql=read.call_args.args[0]
        self.assertIn("FORCE INDEX (PRIMARY) WHERE x.device_id=%s AND x.field_id=%s",sql)
        self.assertIn("ORDER BY x.observed_at_utc DESC LIMIT 1",sql)
        self.assertIn("e.mapping_revision=b.mapping_revision",sql)
        self.assertIn("AND e.signal_id <=> b.signal_id",sql)
        self.assertIn("JOIN rakurs_modbus_poll_fingerprints fp",sql)
        # The newest row still precedes the outer evidence check. Do not
        # make the inner seek select an older row with matching evidence.
        self.assertLess(sql.index("ORDER BY x.observed_at_utc DESC LIMIT 1"),
                        sql.index("e.mapping_revision=b.mapping_revision"))
        self.assertEqual(result[0]["signal_key"],"load_power")
        self.assertEqual(result[0]["value_decimal"],Decimal("1.139"))
        self.assertTrue(result[0]["report_only"])
        self.assertFalse(result[0]["sign_verified"])
        with patch.object(module,"rows") as read:
            self.assertEqual(module.physical_field_reports(devices[1:]),[])
            read.assert_not_called()

    def test_no_active_physical_binding_does_not_read_samples(self):
        devices=[dict(id=1,kind="inverter",member_verified=1,transport_verified=1)]
        with patch.object(module,"rows",return_value=[]) as read:
            self.assertEqual(module.physical_field_reports(devices),[])
            self.assertEqual(read.call_count,1)

    def test_v128_battery_and_generator_reports_respect_can_source(self):
        devices=[dict(id=i,slot_no=i,device_key=f"deye_inverter_{i}",
                      kind="inverter",member_verified=1,transport_verified=1) for i in (1,2)]
        stamp=datetime(2026,12,8,14,50)
        def row(slot,field,value,unit):
            return dict(device_key=f"deye_inverter_{slot}",field_key=field,
                        value_decimal=Decimal(value),unit=unit,quality="good",
                        observed_at_utc=stamp,ingest_source="rakurs_verified_decoder")
        source=[row(1,"v1053_0217","23","°C"),row(2,"v1053_0217","23","°C"),
                row(1,"p3_0119","-1","A"),row(1,"p3_0118","53.3","V"),
                row(2,"p3_0154","54.2","V"),row(1,"v1053_0512","0.5","h"),
                row(2,"v1053_0512","5161.8","h"),row(1,"v1053_0539","0","h")]
        keys=list(module.LIVE_FIELD_REPORTS)
        bindings=[dict(id=i+1,field_key=k,device_id=slot)
                  for slot in (1,2) for i,k in enumerate(keys)]
        with patch.object(module,"rows",side_effect=[bindings,source]) as read:
            result=module.physical_field_reports(devices)
        params=read.call_args.args[1]
        pairs=set(zip(params[::2],params[1::2]))
        self.assertIn((1,keys.index("v1053_0217")+1),pairs)
        self.assertNotIn((2,keys.index("v1053_0217")+1),pairs)
        values={(r["device_key"],r["signal_key"]):r for r in result}
        self.assertEqual(len(values),6)
        self.assertNotIn(("deye_inverter_2","bms_temperature"),values)
        self.assertNotIn(("deye_inverter_1","bms_current"),values)
        bms=values[("deye_inverter_1","bms_temperature")]
        self.assertEqual(bms["value_decimal"],Decimal(23))
        self.assertEqual(bms["observed_at_utc"],stamp)
        self.assertEqual(bms["source_slot"],1)
        self.assertTrue(bms["last_accepted_report"])
        self.assertFalse(bms["aggregation_verified"])
        self.assertEqual(values[("deye_inverter_2","generator_total_hours")]["value_decimal"],Decimal("5161.8"))
        self.assertEqual(values[("deye_inverter_1","generator_day_hours")]["value_decimal"],Decimal(0))

    def test_empty_topology_does_not_invent_devices(self):
        p = describe_topology([])
        self.assertEqual(p["expected_inverters"], 2)
        self.assertEqual(p["registered_inverters"], 0)
        self.assertTrue(p["shared_battery"])
        self.assertIsNone(p["battery_soc_percent"])
        self.assertFalse(p["aggregate_verified"])
        self.assertEqual(p["aggregate_values"], {})
        self.assertEqual(p["devices"], [])

    def test_two_registered_devices_not_assumed_master_or_slave(self):
        p = describe_topology([
            {"device_key": "deye_one", "model": MODEL},
            {"device_key": "deye_two", "model": MODEL},
        ])
        self.assertEqual(p["completeness"], "registered")
        self.assertTrue(all(i["parallel_role"] == "unverified" for i in p["devices"]))
        self.assertTrue(all(i["modbus_address"] is None for i in p["devices"]))
        self.assertIsNone(p["battery_soc_percent"])

    def test_topology_api_preserves_real_slot_numbers(self):
        p = describe_topology([
            {"device_key": "deye_inverter_1", "slot_no": 1, "model": MODEL},
            {"device_key": "deye_inverter_2", "slot_no": 2, "model": MODEL},
        ])
        self.assertEqual(
            [(item["device_key"], item["slot_no"]) for item in p["devices"]],
            [("deye_inverter_1", 1), ("deye_inverter_2", 2)],
        )

    def test_power_sum_needs_explicit_provenance_and_two_fresh_unique_sources(self):
        t = datetime(2026, 11, 24, 18, 0, tzinfo=timezone.utc)
        two = [
            dict(signal_key="pv_power", unit="кВт", quality="good",
                 device_key="unit_one", value_decimal=Decimal("5.1"),
                 observed_at_utc=t - timedelta(seconds=45)),
            dict(signal_key="pv_power", unit="кВт", quality="good",
                 device_key="unit_two", value_decimal=Decimal("6.2"),
                 observed_at_utc=t - timedelta(seconds=90)),
        ]
        self.assertIsNone(verified_pv_sum(two, independently_measured=False, now_utc=t))
        allowed = verified_pv_sum(two, independently_measured=True, now_utc=t)
        self.assertEqual(allowed["value_decimal"], "11.3")
        self.assertIsNone(verified_pv_sum(two[:1], independently_measured=True, now_utc=t))
        self.assertIsNone(verified_pv_sum([two[0], {**two[1], "device_key": "unit_one"}],
                                           independently_measured=True, now_utc=t))
        self.assertIsNone(verified_pv_sum([two[0], {**two[1], "quality": "simulated"}],
                                           independently_measured=True, now_utc=t))
        self.assertIsNone(verified_pv_sum([two[0], {**two[1],
                      "observed_at_utc": t - timedelta(minutes=20)}],
                      independently_measured=True, now_utc=t))
        self.assertIsNone(verified_pv_sum([two[0], {**two[1],
                      "observed_at_utc": t - timedelta(seconds=220)}],
                      independently_measured=True, now_utc=t))
        self.assertIsNone(verified_pv_sum([two[0], {**two[1], "unit": "W"}],
                                           independently_measured=True, now_utc=t))


class EnergyProfileTests(unittest.TestCase):
    def test_kyiv_calendar_dst(self):
        self.assertEqual(len(module.profile_bounds(datetime(2026,3,29),"day")),23)
        autumn=module.profile_bounds(datetime(2026,10,25),"day")
        self.assertEqual(len(autumn),25)
        self.assertEqual(len(set(b[3] for b in autumn)),25)
        self.assertEqual(len(module.profile_bounds(datetime(2024,2,10),"month")),29)
        self.assertEqual(sum((hi-lo).total_seconds() for lo,hi,*_ in module.profile_bounds(datetime(2026,10,5),"month")),745*3600)

    def test_year_calendar_bounds(self):
        for year,days in [(2024,366),(2026,365)]:
            buckets=module.profile_bounds(datetime(year,11,25),"year")
            self.assertEqual(len(buckets),12)
            self.assertEqual([b[2] for b in buckets],[f"{i:02}" for i in range(1,13)])
            self.assertEqual(buckets[0][3],f"{year}-01-01")
            self.assertEqual(sum((hi-lo).total_seconds() for lo,hi,*_ in buckets),days*86400)
            self.assertTrue(all(a[1]==b[0] for a,b in zip(buckets,buckets[1:])))

    def test_counter_zero_null_reset_and_partial(self):
        lo,hi,*_=module.profile_bounds(datetime(2026,11,25),"day")[0]
        base=dict(first_at=lo,last_at=hi,n=2,valid_n=2,unit="kWh",opening=Decimal("10"),closing=Decimal("10"),decreases=0)
        self.assertEqual(module.profile_reading(base,lo,hi)["value"],0)
        self.assertEqual(module.profile_reading(base,lo,hi)["status"],"full")
        self.assertEqual(module.profile_reading(dict(base,decreases=1),lo,hi)["status"],"reset")
        self.assertEqual(module.profile_reading(dict(base,valid_n=1),lo,hi)["status"],"invalid")
        self.assertEqual(module.profile_reading(dict(base,first_at=lo+timedelta(seconds=1)),lo,hi)["status"],"partial")
        self.assertIsNone(module.profile_reading(None,lo,hi)["value"])

class ParallelApiTests(unittest.TestCase):
    def setUp(self):
        module.app.config.update(
            TESTING=True, SECRET_KEY="parallel-testing-key",
            AUTH_READY=True, SESSION_COOKIE_SECURE=False,
        )
        self.client = module.app.test_client()
        with self.client.session_transaction() as sess:
            sess["uid"] = 123
            sess["ver"] = 1
            sess["at"] = int(time.time())
        self.db_calls = []
        self.fake_devices = []

        def fake_one(sql, params=()):
            if "FROM rakurs_users WHERE id=%s" in sql:
                return {"id": 123, "username": "tester", "role": "admin",
                        "is_active": 1, "session_version": 1}
            return None

        def fake_rows(sql, params=()):
            self.db_calls.append((sql, params))
            if "FROM rakurs_devices AS d" in sql:
                return [dict(item, slot_no=item.get("slot_no", i + 1))
                        for i, item in enumerate(self.fake_devices)]
            if sql.startswith("SELECT id,signal_key FROM rakurs_signals WHERE signal_key IN"):
                return [{"id":i+1,"signal_key":k} for i,k in enumerate(params)]
            if "FROM rakurs_samples AS m" in sql or "AS latest_signal" in sql:
                return [{
                    "signal_key": "pv_power", "label_uk": "Генерація PV",
                    "unit": "кВт", "value_decimal": Decimal("5.1"),
                    "quality": "good", "observed_at_utc":
                      datetime(2026, 11, 24, 20, 0),
                    "device_key": "inverter_1",
                }]
            if "FROM rakurs_device_events AS e" in sql:
                return []
            return []

        self.p_one = patch.object(module, "one", side_effect=fake_one)
        self.p_rows = patch.object(module, "rows", side_effect=fake_rows)
        self.p_one.start()
        self.p_rows.start()
        self.addCleanup(self.p_one.stop)
        self.addCleanup(self.p_rows.stop)

    def test_profile_unverified_when_database_has_only_simulation(self):
        response = self.client.get("/api/v1/parallel")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["registered_inverters"], 0)
        self.assertTrue(payload["shared_battery"])
        self.assertFalse(payload["rs485_topology_verified"])
        self.assertFalse(payload["aggregate_verified"])
        self.assertIsNone(payload["battery_soc_percent"])
        self.assertEqual(len(self.db_calls), 1)
        sql, params = self.db_calls[0]
        self.assertIn("pg.group_key=%s", sql)
        self.assertIn("deye_sun20k_parallel_shared_battery", params)

    def test_api_exposes_slot_one_and_two_for_real_picker(self):
        self.fake_devices = [
            {"id": 2, "device_key": "deye_inverter_1",
             "slot_no": 1, "model": MODEL, "kind": "inverter"},
            {"id": 3, "device_key": "deye_inverter_2",
             "slot_no": 2, "model": MODEL, "kind": "inverter"},
        ]
        response = self.client.get("/api/v1/parallel")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(d["device_key"], d["slot_no"])
             for d in response.get_json()["devices"]],
            [("deye_inverter_1", 1), ("deye_inverter_2", 2)],
        )

    def test_device_readings_are_scoped_and_never_aggregated(self):
        self.fake_devices = [
            {"id": 21, "device_key": "inverter_1", "model": MODEL,
             "kind": "inverter", "serial_number": None},
            {"id": 22, "device_key": "inverter_2", "model": MODEL,
             "kind": "inverter", "serial_number": None},
        ]
        response = self.client.get("/api/v1/parallel/latest?device=inverter_1")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["values"]["pv_power"]["value_decimal"], "5.1")
        self.assertFalse(payload["aggregation_verified"])
        self.assertIsNone(payload["shared_battery_soc"])
        self.assertIsNone(payload["total_values"])
        query = next((q for q, params in self.db_calls
                      if "AS latest_signal" in q), "")
        self.assertIn("WHERE mx.device_id=%s AND mx.signal_id=%s", query)
        self.assertNotIn("m.quality=", query)
        self.assertIn("ORDER BY mx.observed_at_utc DESC LIMIT 1", query)
        self.assertFalse(any("INSERT " in sql or "UPDATE " in sql
                             for sql, params in self.db_calls))

    def test_batch_snapshot_preserves_exact_per_device_values_and_nulls(self):
        self.fake_devices = [{"id":21,"device_key":"inverter_1","model":MODEL},
                             {"id":22,"device_key":"inverter_2","model":MODEL}]
        first=datetime(2026,11,25,0,16,18,785)
        second=datetime(2026,11,25,0,16,18,786)
        original=module.rows.side_effect
        def query(sql,params=()):
            if "AS latest_signal" in sql:
                pairs=[(did,i+1) for did in (21,22) for i,_ in enumerate(module.PARALLEL_SIGNAL_KEYS)]
                self.assertEqual(params,tuple(v for pair in pairs for v in pair))
                self.assertEqual(sql.count("AS latest_signal"),len(pairs))
                self.assertEqual(sql.count("UNION ALL"),len(pairs)-1)
                self.assertIn("ORDER BY mx.observed_at_utc DESC LIMIT 1",sql)
                return [{"device_key":"inverter_1","signal_key":"pv_power","value_decimal":Decimal("5.1"),"unit":"кВт","observed_at_utc":first,"quality":"good"},
                        {"device_key":"inverter_2","signal_key":"pv_power","value_decimal":None,"unit":"кВт","observed_at_utc":second,"quality":"unknown"},
                        {"device_key":"unregistered","signal_key":"pv_power","value_decimal":99}]
            return original(sql,params)
        with patch.object(module,"rows",side_effect=query):
            r=self.client.get("/api/v1/parallel/snapshot")
        self.assertEqual(r.status_code,200)
        p=r.get_json()
        self.assertEqual(p["snapshot_api"],1)
        self.assertIn("Server-Timing",r.headers)
        self.assertIn("dbread;dur=",r.headers["Server-Timing"])
        self.assertIn("snapshot_latest;dur=",r.headers["Server-Timing"])
        self.assertFalse(p["aggregation_verified"])
        self.assertEqual([d["slot_no"] for d in p["devices"]],[1,2])
        self.assertEqual(p["devices"][0]["values"]["pv_power"]["value_decimal"],"5.1")
        self.assertIsNone(p["devices"][1]["values"]["pv_power"]["value_decimal"])
        self.assertTrue(p["devices"][0]["values"]["pv_power"]["observed_at_utc"].endswith(".000785Z"))
        self.assertTrue(p["devices"][1]["values"]["pv_power"]["observed_at_utc"].endswith(".000786Z"))
        self.assertEqual(len(self.db_calls),2)

    def test_batch_snapshot_requires_authentication(self):
        response=module.app.test_client().get("/api/v1/parallel/snapshot")
        self.assertEqual(response.status_code,401)
        self.assertNotIn("Server-Timing",response.headers)

    def test_batch_snapshot_empty_registration_does_not_query_samples(self):
        r=self.client.get("/api/v1/parallel/snapshot")
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.get_json()["devices"],[])
        self.assertEqual(len(self.db_calls),1)

    def test_rejects_unregistered_devices_and_unsafe_keys(self):
        self.assertEqual(self.client.get(
            "/api/v1/parallel/latest?device=simulated_deye_sg05lp3").status_code, 404)
        self.assertEqual(self.client.get(
            "/api/v1/parallel/latest?device=evil%27%3Bdrop").status_code, 400)
        self.assertEqual(self.client.get(
            "/api/v1/parallel/events?device=").status_code, 400)

    def test_exact_archival_frame_queries_both_registered_ids(self):
        self.fake_devices=[{"id":21,"device_key":"inverter_1","model":MODEL},{"id":22,"device_key":"inverter_2","model":MODEL}]
        at=datetime(2026,11,25,0,16,18,786)
        data=[{"device_id":21,"signal_key":"pv_power","value_decimal":Decimal("5.1"),"observed_at_utc":at,"unit":"кВт","quality":"good"}]
        original=module.rows.side_effect
        def query(sql,params=()):
            if "m.observed_at_utc=%s AND s.signal_key IN" in sql:
                self.assertEqual(params[:3],(21,22,at))
                return data
            return original(sql,params)
        with patch.object(module,"rows",side_effect=query):
            r=self.client.get("/api/v1/parallel/frame?at=2026-11-25T00:16:18.000786Z")
        self.assertEqual(r.status_code,200)
        payload=r.get_json()
        self.assertEqual(payload["at"],"2026-11-25T00:16:18.000786Z")
        self.assertEqual(payload["devices"][0]["values"]["pv_power"]["value_decimal"],"5.1")
        self.assertEqual(payload["devices"][1]["values"],{})
        self.assertEqual(self.client.get("/api/v1/parallel/frame?at=2026-11-25T00:16:18").status_code,400)

    def test_prior_archival_frame_retains_original_timestamps_and_bounds(self):
        self.fake_devices=[{"id":21,"device_key":"inverter_1","model":MODEL},{"id":22,"device_key":"inverter_2","model":MODEL}]
        at=datetime(2026,11,25,0,16,18,786)
        def sample(device,key,lag,value):
            return {"device_id":device,"signal_key":key,"value_decimal":value,
                    "observed_at_utc":at-lag,"unit":"кВт","quality":"good"}
        data=[sample(21,"pv_power",timedelta(microseconds=1),Decimal("0")),
              sample(22,"pv_power",timedelta(seconds=90),Decimal("5.1")),
              sample(21,"grid_power",timedelta(seconds=90,microseconds=1),Decimal("1")),
              sample(22,"grid_power",timedelta(microseconds=-1),Decimal("1")),
              sample(21,"battery_power",timedelta(seconds=1),None)]
        original=module.rows.side_effect
        signal_ids={key:idx for idx,key in enumerate(module.PARALLEL_SIGNAL_KEYS,1)}
        def query(sql,params=()):
            if sql.startswith("SELECT id,signal_key FROM rakurs_signals"):
                return [{"id":signal_ids[k],"signal_key":k} for k in params if k in signal_ids]
            if "x.observed_at_utc BETWEEN %s AND %s" in sql:
                pairs=[(did,signal_ids[key]) for did in (21,22) for key in module.PARALLEL_SIGNAL_KEYS]
                self.assertEqual(params,tuple(v for did,sid in pairs for v in (did,sid,at-timedelta(seconds=90),at)))
                self.assertEqual(sql.count("ORDER BY x.observed_at_utc DESC LIMIT 1"),len(pairs))
                self.assertEqual(sql.count("UNION ALL"),len(pairs)-1)
                self.assertEqual(sql.count("WHERE x.device_id=%s AND x.signal_id=%s"),len(pairs))
                self.assertEqual(sql.count("FORCE INDEX (PRIMARY)"),len(pairs))
                self.assertNotIn("x.device_id=d.id",sql)
                return data
            return original(sql,params)
        with patch.object(module,"rows",side_effect=query):
            r=self.client.get("/api/v1/parallel/frame?mode=prior&at=2026-11-25T00:16:18.000786Z")
        self.assertEqual(r.status_code,200)
        p=r.get_json()
        self.assertEqual(p["frame_mode"],"prior")
        self.assertFalse(p["aggregate_verified"])
        a,b=[d["values"] for d in p["devices"]]
        self.assertEqual(a["pv_power"]["value_decimal"],"0")
        self.assertEqual(a["pv_power"]["observed_at_utc"],"2026-11-25T00:16:18.000785Z")
        self.assertEqual(a["pv_power"]["cursor_lag_us"],1)
        self.assertEqual(b["pv_power"]["cursor_lag_us"],90000000)
        self.assertNotIn("grid_power",a)
        self.assertNotIn("grid_power",b)
        self.assertIsNone(a["battery_power"]["value_decimal"])
        self.assertEqual(self.client.get("/api/v1/parallel/frame?mode=nearest&at=2026-11-25T00:16:18Z").status_code,400)

    def test_events_scoped_to_physical_device(self):
        self.fake_devices = [{"id": 21, "device_key": "inverter_1",
                              "kind": "inverter", "model": MODEL}]
        result = self.client.get("/api/v1/parallel/events?device=inverter_1")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.get_json()["events"], [])
        sql = next((q for q, _ in self.db_calls
                    if "FROM rakurs_device_events AS e" in q), "")
        self.assertIn("WHERE e.device_id=%s", sql)

    def test_individual_history_does_not_mix_devices_or_simulation(self):
        self.fake_devices = [
            {"id": 21, "device_key": "inverter_1", "model": MODEL}
        ]
        res = self.client.get(
            "/api/v1/parallel/history?device=inverter_1&key=pv_power&hours=24")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["device_key"], "inverter_1")
        sql = next(q for q, _ in self.db_calls
                   if "FROM rakurs_samples AS m" in q)
        self.assertIn("WHERE m.device_id=%s", sql)
        self.assertIn("s.signal_key=%s", sql)
        self.assertNotIn("m.quality=", sql)
        self.assertEqual(self.client.get(
            "/api/v1/parallel/history?device=inverter_1&key=unknown_metric").status_code, 400)
        self.assertEqual(self.client.get(
            "/api/v1/parallel/history?device=inverter_1&key=pv_power&hours=169").status_code, 400)

    def test_device_modbus_fields_are_scoped_to_single_inverter(self):
        self.fake_devices = [
            {"id": 22, "device_key": "inverter_2", "model": MODEL}
        ]
        res = self.client.get(
            "/api/v1/parallel/modbus-fields?device=inverter_2")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["count"], 0)
        self.assertFalse(res.get_json()["verified_only"])
        sql, params = next((q, p) for q, p in self.db_calls
                           if "FROM rakurs_modbus_fields f" in q)
        self.assertEqual(params, (22, 22))
        self.assertIn("d.id=%s AND d.kind='inverter'", sql)
        self.assertIn("WHERE device_id=%s GROUP BY device_id,field_id", sql)
        self.assertIn("MAX(observed_at_utc) AS latest_at", sql)
        self.assertIn("AS newest ON newest.field_id=f.id", sql)
        self.assertIn("m.device_id=newest.device_id", sql)
        self.assertIn("m.field_id=newest.field_id AND m.observed_at_utc=newest.latest_at", sql)
        self.assertIn("b.device_id=d.id AND b.field_id=f.id", sql)
        self.assertIn("e.mapping_revision=b.mapping_revision", sql)
        self.assertIn("m.ingest_source='rakurs_verified_decoder'", sql)
        self.assertNotIn("f.verified=1", sql)
        self.assertNotIn("GROUP BY field_id", sql)
        # Provenance checks label results; they must not filter out legacy,
        # missing or bad-quality rows.
        self.assertNotIn("WHERE m.quality", sql)
        self.assertNotIn("WHERE m.ingest_source", sql)
        self.assertEqual(res.get_json()["coverage"]["catalog"], 0)
        self.assertFalse(res.get_json()["aggregation_verified"])

    def test_retired_parallel_simulation_api_is_not_available(self):
        for endpoint in (
            "/api/v1/parallel/simulation",
            "/api/v1/parallel/simulation/latest?device=sim_deye20k_parallel_1",
            "/api/v1/parallel/simulation/raw?device=sim_deye20k_parallel_1",
            "/api/v1/parallel/simulation/fields?device=sim_deye20k_parallel_1",
        ):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.client.get(endpoint).status_code, 404)

    def test_global_reads_are_scoped_to_one_stable_mysql_device(self):
        observed = []
        def one_real(sql, params=()):
            observed.append((sql, params))
            if "FROM rakurs_users WHERE id=%s" in sql:
                return {"id":123,"username":"tester","role":"admin",
                        "is_active":1,"session_version":1}
            if "SELECT d.id AS id" in sql:
                return {"id":21}
            if "m.value_decimal" in sql:
                return {"signal_key":"pv_power","unit":"кВт",
                        "quality":"simulated","value_decimal":Decimal("5.1")}
            if "SELECT COUNT(*)" in sql:
                return {"n":0}
            return None

        def mixed_rows(sql, params=()):
            observed.append((sql, params))
            if sql.startswith("SELECT id,signal_key FROM rakurs_signals WHERE signal_key IN"):
                return [{"id":i+1,"signal_key":k} for i,k in enumerate(params)]
            if "FROM rakurs_modbus_fields f" in sql:
                self.assertEqual(params,(21,21))
                return [{"field_key":"p3_0220","group_name":"PV","registers_json":"[672,673,674,675,727,728,729,730]",
                         "binding_active":0,"physical_verified":0,"quality":"simulated",
                         "unit":"W","value_decimal":Decimal("5100")}]
            return [{"signal_key":"pv_power","unit":"кВт","quality":"simulated",
                     "value_decimal":Decimal("5.1")}] if "m.value_decimal" in sql else []

        with patch.object(module, "one", side_effect=one_real), \
             patch.object(module, "rows", side_effect=mixed_rows):
            r = self.client.get("/api/v1/latest?keys=pv_power")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["primary_device_id"], 21)
            self.assertEqual(r.get_json()["values"]["pv_power"]["value_decimal"], "5.1")
            h = self.client.get("/api/v1/history?key=pv_power&hours=24")
            self.assertEqual(h.status_code, 200)
            self.assertEqual(h.get_json()["primary_device_id"], 21)
            m = self.client.get("/api/v1/modbus-fields")
            self.assertEqual(m.status_code, 200)
            self.assertEqual(m.get_json()["primary_device_id"], 21)
            self.assertEqual(m.get_json()["fields"][0]["field_key"],"p3_0220")
            self.assertEqual(m.get_json()["catalog"]["unique_field_addresses"],8)
            self.assertEqual(m.get_json()["address_inventory"]["verified_fc_words"],0)
            self.assertEqual(m.get_json()["coverage"]["unverified"],1)
            home = self.client.get("/")
            self.assertEqual(home.status_code, 200)
            self.assertIn(">5,1<", home.get_data(as_text=True))
            latest_sql, latest_params = next((q,p) for q,p in observed if "AS latest_signal" in q)
            self.assertIn("WHERE mx.device_id=%s AND mx.signal_id=%s", latest_sql)
            self.assertEqual(latest_params, (21,1,"pv_power"))
            self.assertIn("NOT (m.ingest_source <=> 'rakurs_verified_decoder') OR EXISTS", latest_sql)
            self.assertIn("e.mapping_revision=b.mapping_revision", latest_sql)
            self.assertNotIn("m.quality='good'", latest_sql)

    def test_overview_uses_parallel_first_slot_not_old_single_device(self):
        observed = []
        original_devices = [
            {"id": 21, "device_key": "inverter_1", "slot_no": 1,
             "model": MODEL, "kind": "inverter"},
            {"id": 22, "device_key": "inverter_2", "slot_no": 2,
             "model": MODEL, "kind": "inverter"},
        ]
        self.fake_devices = original_devices
        def one_choice(sql, params=()):
            observed.append((sql, params))
            if "FROM rakurs_users WHERE id=%s" in sql:
                return {"id":123,"username":"tester","role":"admin",
                        "is_active":1,"session_version":1}
            if "SELECT d.id AS id" in sql:
                return {"id":21}
            if "FROM rakurs_samples AS m" in sql:
                return {"signal_key":"pv_power","unit":"кВт",
                        "value_decimal":Decimal("5.1"),"quality":"good"}
            if "COUNT(*)" in sql:
                return {"n":0}
            return None
        with patch.object(module, "one", side_effect=one_choice):
            home=self.client.get("/")
            self.assertEqual(home.status_code,200)
            d1=self.client.get("/api/v1/latest?keys=pv_power").get_json()
            self.assertEqual(d1["primary_device_id"],21)
            d2=self.client.get(
                "/api/v1/latest?keys=pv_power&device=inverter_2").get_json()
            self.assertEqual(d2["primary_device_id"],22)
            self.assertEqual(self.client.get(
                "/api/v1/history?key=pv_power&device=inverter_2"
                ).get_json()["primary_device_id"],22)
            self.assertEqual(self.client.get(
                "/api/v1/modbus-fields?device=inverter_2"
                ).get_json()["primary_device_id"],22)
            self.assertEqual(self.client.get(
                "/api/v1/latest?keys=pv_power&device=simulated_deye_sg05lp3"
                ).status_code,404)
            self.assertEqual(self.client.get(
                "/api/v1/latest?keys=pv_power&device=x%27%3BDROP"
                ).status_code,400)
        sql = next(sql for sql,_ in observed if "SELECT d.id AS id" in sql)
        self.assertIn("JOIN rakurs_parallel_members",sql)
        self.assertIn("pm.slot_no IN (1,2)",sql)
        self.assertNotIn("FROM rakurs_samples ORDER BY device_id",sql)

    def test_energy_profile_scoped_sources_and_no_synthetic_shared_counter(self):
        self.fake_devices=[{"id":21,"device_key":"inverter_1","model":MODEL,"slot_no":1},
                           {"id":22,"device_key":"inverter_2","model":MODEL,"slot_no":2}]
        buckets=module.profile_bounds(datetime(2026,11,25),"day")
        lo,hi,*_=buckets[0]
        def fixture(requests,period,tolerance=None):
            self.assertEqual(len(period),24)
            self.assertEqual(requests,[(21,list(module.ENERGY_COUNTERS)),(22,["pv_energy_total"])])
            return [dict(device_id=device,bucket=0,signal_key=k,unit="kWh",n=2,valid_n=2,first_at=lo,last_at=hi,
                         opening=Decimal("10"),closing=Decimal("11" if device==22 else "12"),decreases=0)
                    for device,keys in requests for k in keys]
        with patch.object(module,"hourly_counter_batch_rows",side_effect=fixture) as query,patch.object(module,"profile_counter_rows") as legacy:
            r=self.client.get("/api/v1/energy/profile?date=2026-11-25&period=day")
            legacy.assert_not_called()
        self.assertEqual(r.status_code,200)
        p=r.get_json()
        query.assert_called_once()
        self.assertEqual(p["buckets"][0]["channels"]["pv1"]["value"],"2")
        self.assertEqual(p["buckets"][0]["channels"]["load_energy_total"]["value"],"2")
        self.assertFalse(p["aggregation_verified"])
        self.assertEqual(p["sources"]["load_energy_total"]["device"],"inverter_1")
        self.assertEqual(p["sources"]["pv2"]["device"],"inverter_2")
        self.assertEqual(p["buckets"][0]["channels"]["pv2"]["value"],"1")
        self.assertIsNone(p["buckets"][1]["channels"]["pv2"]["value"])
        self.assertEqual(self.client.get("/api/v1/energy/profile?date=2026-02-30").status_code,400)
        with patch.object(module,"profile_counter_rows",return_value=[]) as annual_query:
            annual=self.client.get("/api/v1/energy/profile?date=2026-11-25&period=year")
        self.assertEqual(annual.status_code,200)
        self.assertEqual(len(annual.get_json()["buckets"]),12)
        self.assertEqual(annual_query.call_count,2)
        self.assertEqual(self.client.get("/api/v1/energy/profile?date=2026-11-25&period=week").status_code,400)
        self.assertEqual(module.app.test_client().get("/api/v1/energy/profile?date=2026-11-25").status_code,401)

    def test_requires_authenticated_access(self):
        module.app.config.update(SECRET_KEY="parallel-testing-key")
        guest = module.app.test_client()
        self.assertEqual(guest.get("/api/v1/parallel").status_code, 401)
        self.assertEqual(guest.get("/api/v1/parallel/latest?device=inverter_1").status_code,
                         401)


if __name__ == "__main__":
    unittest.main()
