"""V88.3: coverage labels count physical evidence, not catalog or legacy flags."""
from datetime import timedelta
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone import app as m, parallel_blueprint as parallel_routes, archive_modbus_blueprint as archive_modbus_routes

class CoverageTests(unittest.TestCase):
    def test_coverage_partitions_and_binding_counts(self):
        def row(active=0,verified=0,value=None,text=None,age=None):
            return dict(binding_active=active,physical_verified=verified,
                        value_decimal=value,value_text=text,age_seconds=age)
        data=[row(1,1,0,age=120),row(1,1,text="0000",age=121),
              row(1,0,42,age=1),row(1,0),row(0,0,0,age=1),row()]
        self.assertEqual(m.modbus_coverage(data),dict(catalog=6,active=4,
            verified=2,fresh=1,archived=1,unverified=2,missing=2,active_without_evidence=2))
        self.assertEqual([r["coverage_state"] for r in data],
            ["fresh","archived","unverified","missing","unverified","missing"])
    def test_v129_missing_reasons_are_separate_from_coverage(self):
        device=dict(model="SUN-20K-SG05LP3-EU-SM2",slot_no=2,
                    device_key="deye_inverter_2",kind="inverter",
                    member_verified=1,transport_verified=1)
        def row(key,group="BMS",name="",**kwargs):
            return dict(field_key=key,group_name=group,field_name=name,**kwargs)
        data=[row("p3_0117"),row("v1053_0217"),row("p3_0233","PV"),
              row("p3_0246","Battery 1","Battery 1 Voltage"),
              row("p3_0157","Battery",derived=1),
              row("p3_0016","Control","(unnamed switch)",binding_active=1,physical_verified=1,value_text="Switch enabled",age_seconds=4),
              row("p3_0120",binding_active=1),
              row("p3_0118",value_decimal=0)]
        coverage=m.modbus_coverage(data)
        reasons=m.annotate_modbus_availability(data,device)
        self.assertEqual(sum(reasons.values()),coverage["missing"])
        self.assertEqual(reasons,{"not_applicable_can":2,"not_applicable_mppt":1,
                                  "extended_battery_unavailable":1,"derived_not_commissioned":1,
                                  "active_without_record":1})
        self.assertEqual(data[3]["field_name_uk"],"Модуль 1 · Напруга")
        self.assertEqual(data[5]["field_name_uk"],"Дозвіл увімкнення інвертора")
        self.assertNotIn("missing_reason",data[5])
        self.assertNotIn("missing_reason",data[7])
        self.assertEqual(m.modbus_coverage(data),coverage)

    def test_v129_unknown_topology_does_not_claim_inapplicability(self):
        data=[dict(field_key="p3_0117",group_name="BMS",coverage_state="missing"),
              dict(field_key="p3_0233",group_name="PV",coverage_state="missing")]
        self.assertEqual(m.annotate_modbus_availability(data,{}),{"uncommissioned":2})

    def test_legacy_and_parallel_catalog_missing_reason_parity(self):
        d=dict(id=2,model="SUN-20K-SG05LP3-EU-SM2",slot_no=2,device_key="deye_inverter_2",
               kind="inverter",member_verified=1,transport_verified=1)
        def fields(*args,**kwargs):
            return [dict(field_key="p3_0117",group_name="BMS"),dict(field_key="p3_0233",group_name="PV"),
                    dict(field_key="p3_0030",group_name="Control")]
        with m.app.test_request_context("/api/v1/modbus-fields"),patch.object(m,"selected_overview_device_id",return_value=2),patch.object(m,"parallel_registered_devices",return_value=[d]),patch.object(m,"latest_modbus_fields",side_effect=fields),patch.object(m,"one",return_value={"n":819}):
            legacy=archive_modbus_routes.modbus_fields().get_json()
        with m.app.test_request_context("/api/v1/parallel/modbus-fields"),patch.object(m,"parallel_selected_device",return_value=d),patch.object(m,"latest_modbus_fields",side_effect=fields),patch.object(m,"one",return_value={"n":819}):
            parallel=parallel_routes.parallel_device_modbus().get_json()
        self.assertEqual(legacy,parallel)
        self.assertEqual(legacy["missing_reasons"],parallel["missing_reasons"])
        self.assertEqual(legacy["fields"],parallel["fields"])
        self.assertEqual(legacy["coverage"],parallel["coverage"])

    def test_future_timestamp_never_fresh(self):
        row=dict(binding_active=1,physical_verified=1,value_decimal=1,age_seconds=-1)
        self.assertEqual(m.modbus_coverage([row])["fresh"],0)
    def test_indexed_exact_lookup_and_identity(self):
        with patch.object(m,"rows",return_value=[]) as q:
            self.assertEqual(m.latest_modbus_fields(2),[])
        sql,params=q.call_args.args
        self.assertEqual(params,(2,2))
        self.assertIn("MAX(observed_at_utc) AS latest_at",sql)
        self.assertIn("WHERE device_id=%s GROUP BY device_id,field_id",sql)
        self.assertIn("m.device_id=newest.device_id",sql)
        self.assertIn("m.field_id=newest.field_id AND m.observed_at_utc=newest.latest_at",sql)
        self.assertIn("e.mapping_revision=b.mapping_revision",sql)
        self.assertIn("d.serial_number=b.serial_number",sql)
        self.assertIn("p.member_verified=1",sql)
        self.assertIn("p.transport_verified=1",sql)
        self.assertIn("m.ingest_source='rakurs_verified_decoder'",sql)
        self.assertNotIn("GROUP BY field_id",sql)


    def test_single_field_lookup_preserves_device_scope(self):
        with patch.object(m,"rows",side_effect=[[{"id":23}],[]]) as q:
            self.assertEqual(m.latest_modbus_fields(2,field_key="p3_0023"),[])
        self.assertEqual(q.call_count,2)
        self.assertEqual(q.call_args_list[0].args,("SELECT id FROM rakurs_modbus_fields WHERE field_key=%s",("p3_0023",)))
        sql,params=q.call_args.args
        self.assertEqual(params,(2,2,23,23))
        self.assertEqual(sql.count("%s"),len(params))
        self.assertIn("WHERE device_id=%s AND field_id=%s ORDER BY observed_at_utc DESC LIMIT 1",sql)
        self.assertIn("WHERE f.id=%s ORDER BY f.id LIMIT 700",sql)
        self.assertNotIn("GROUP BY",sql)
        self.assertNotIn("MAX(observed_at_utc)",sql)
        self.assertIn("e.mapping_revision=b.mapping_revision",sql)
        self.assertIn("d.serial_number=b.serial_number",sql)

    def test_modbus_derived_summary_losses_and_battery_cycles(self):
        device = dict(id=2, model="SUN-20K-SG05LP3-EU-SM2", slot_no=2, device_key="deye_inverter_2",
                      kind="inverter", member_verified=1, transport_verified=1)
        def vrow(key, val, unit="kWh", fid=1002):
            return dict(field_key=key, binding_active=1, physical_verified=1, unit=unit,
                        value_decimal=val, value_text=None, observed_at_utc="2026-12-21T19:14:11Z",
                        age_seconds=30, evidence_frame_id=fid, evidence_poll_id=2002)
        rows = [
            vrow("p3_0126", "6.4"), vrow("p3_0128", "3861.5"), vrow("p3_0129", "3619.5"),
            vrow("p3_0134", "15884.5"), vrow("p3_0135", "36.2"), vrow("p3_0137", "16842.9"),
            vrow("p3_0139", "57.5"), vrow("p3_0141", "2246.5"),
            vrow("p3_0142", "2.6"), vrow("p3_0195", "85", unit="W", fid=1099),
            vrow("p3_0021", "600", unit="Ah"), vrow("p3_0161", "420", unit="Ah"),
        ]
        profile = {"state": "configured", "profile": {
            "manufacturer": "Deye", "model": "SE-G5.1 Pro-B", "module_count": 6,
            "nominal_voltage_v": 51.2, "nominal_ah_if_parallel": 600,
            "nominal_kwh": 30.72, "nominal_window_kwh_at_recommended_dod": 27.648,
        }}
        summary = m.modbus_derived_summary(rows, device, profile=profile)
        self.assertEqual(summary["method"], "modbus_derived_summary_v1")
        self.assertFalse(summary["physical_capacity_verified"])
        self.assertFalse(summary["zero_point_verified"])
        self.assertEqual(summary["losses"]["p3_0195"]["value"], 85.0)
        self.assertEqual(summary["losses"]["p3_0142"]["value"], 2.6)
        l143 = summary["losses"]["p3_0143"]
        self.assertEqual(l143["state"], "available")
        self.assertEqual(l143["with_generator_kwh"], 1067.4)
        self.assertEqual(l143["without_generator_kwh"], 1009.9)
        self.assertEqual(l143["loss_pct_with_generator"], 4.89)
        self.assertEqual(l143["loss_pct_without_generator"], 4.64)
        self.assertTrue(l143["same_frame"])
        self.assertEqual(summary["battery"]["p3_0158"]["nominal_kwh"], 30.72)
        self.assertEqual(summary["battery"]["p3_0130"]["cycles"], 0.2083)
        self.assertEqual(summary["battery"]["p3_0131"]["cycles"], 125.7)
        empty = m.modbus_derived_summary([dict(vrow("p3_0128", "10"), physical_verified=0)], device,
                                         profile={"state": "not_configured"})
        self.assertEqual(empty["losses"]["p3_0143"]["state"], "missing")
        self.assertEqual(empty["battery"]["p3_0158"]["state"], "missing")
        self.assertEqual(empty["battery"]["p3_0130"]["state"], "missing")
        self.assertEqual(empty["battery"]["p3_0131"]["state"], "missing")

    def test_battery_profile_includes_derived_cycles_from_verified_counters(self):
        from standalone import battery_blueprint as bat_routes, battery_profile as bp
        profile = {"state": "configured", "profile": {
            "manufacturer": "Deye", "model": "SE-G5.1 Pro-B", "module_count": 6,
            "nominal_voltage_v": 51.2, "nominal_ah_if_parallel": 600,
            "nominal_kwh": 30.72, "nominal_window_kwh_at_recommended_dod": 27.648,
        }}
        devices = [
            dict(id=1, slot_no=1, device_key="deye_inverter_1", kind="inverter", member_verified=1, transport_verified=1),
            dict(id=2, slot_no=2, device_key="deye_inverter_2", kind="inverter", member_verified=1, transport_verified=1),
        ]
        def vrow(key, val):
            return dict(field_key=key, binding_active=1, physical_verified=1, unit="kWh",
                        value_decimal=val, value_text=None, observed_at_utc="2026-12-21T22:35:36Z",
                        age_seconds=10, evidence_frame_id=100, evidence_poll_id=200)
        def fake_latest(dev_id, *, field_keys=None):
            self.assertEqual(field_keys, ("p3_0126", "p3_0128"))
            # Deye No.2 clears its own daily register during the day: 0.1 must not be used.
            return [vrow("p3_0126", "6.5"), vrow("p3_0128", "611.7")] if dev_id == 1 else [vrow("p3_0126", "0.1"), vrow("p3_0128", "3861.5")]
        from datetime import datetime as dt
        midnight = dt(2026, 12, 21, 22)
        baseline = {1: "605.2", 2: "3855.1"}
        def fake_one(sql, params):
            self.assertEqual(params[3], "battery_charge_total")
            self.assertEqual(params[1], midnight)
            stamp = midnight - timedelta(seconds=20) if "DESC" in sql else midnight + timedelta(seconds=10)
            return {"at": stamp, "value": baseline[params[0]]}
        with m.app.test_request_context("/api/v1/battery/profile"), \
             patch.object(bp, "public_profile", return_value=profile), \
             patch.object(m, "parallel_registered_devices", return_value=devices), \
             patch.object(m, "latest_modbus_fields", side_effect=fake_latest), \
             patch.object(m, "one", side_effect=fake_one):
            res = bat_routes.battery_engineering_profile().get_json()
        dc = res["derived_cycles"]
        self.assertEqual(dc["slots"]["2"]["p3_0130"]["charge_kwh"], 6.4)
        self.assertEqual(dc["slots"]["2"]["p3_0130"]["device_daily_register_kwh"], 0.1)
        self.assertEqual(dc["shared_today"]["source"], "total_counter_delta_from_midnight")
        self.assertEqual(dc["shared_today"]["kyiv_day"], "2026-12-22")
        with m.app.test_request_context("/api/v1/battery/profile"), \
             patch.object(bp, "public_profile", return_value=profile), \
             patch.object(m, "parallel_registered_devices", return_value=devices), \
             patch.object(m, "latest_modbus_fields", side_effect=fake_latest), \
             patch.object(m, "one", return_value=None):
            gone = bat_routes.battery_engineering_profile().get_json()["derived_cycles"]
        self.assertIsNone(gone["shared_today"])
        self.assertEqual(gone["slots"]["2"]["p3_0130"]["state"], "missing")
        self.assertEqual(gone["slots"]["2"]["p3_0131"]["state"], "available")
        self.assertEqual(dc["method"], "battery_passport_cycles_v1")
        self.assertFalse(dc["actual_capacity_verified"])
        self.assertEqual(dc["shared_today"]["charge_kwh"], 12.9)
        self.assertEqual(dc["shared_today"]["cycles"], 0.4199)
        self.assertEqual(dc["slots"]["1"]["p3_0131"]["cycles"], 19.91)
        self.assertEqual(dc["slots"]["2"]["p3_0131"]["cycles"], 125.7)

if __name__=="__main__":unittest.main()
