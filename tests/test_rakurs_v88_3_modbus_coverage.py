"""V88.3: coverage labels count physical evidence, not catalog or legacy flags."""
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

if __name__=="__main__":unittest.main()
