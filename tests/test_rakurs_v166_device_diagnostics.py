"""Targeted device diagnostic proof, mask width and scope regressions."""
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from werkzeug.exceptions import NotFound
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import app as m, archive_modbus_blueprint as archive_modbus_routes

DEVICE=dict(id=1,slot_no=1,device_key="deye_inverter_1",kind="inverter",
            model="SUN-20K-SG05LP3-EU-SM2",member_verified=1,transport_verified=1,
            modbus_address=1,serial_number="SERIAL")


def row(key,number=None,txt=None,age=10,**changes):
    addresses,unit,_=m.DEVICE_DIAGNOSTIC_FIELDS[key]
    return dict(field_key=key,binding_active=1,physical_verified=1,binding_fc=3,
                binding_start=addresses[0],binding_count=len(addresses),
                binding_offsets=[a-addresses[0] for a in addresses],unit=unit,
                value_decimal=number,value_text=txt,age_seconds=age,
                observed_at_utc=datetime(2026,12,14),evidence_frame_id=12,
                evidence_poll_id=11,evidence_mapping_revision="a"*64)|changes


class DeviceDiagnosticsTest(unittest.TestCase):
    def test_identity_and_unknown_state(self):
        rows=[row("p3_0004",txt="SERIAL"),row("p3_0008",txt="210711851809"),
              row("p3_0002",Decimal(1)),row("p3_0146",Decimal(99)),
              row("p3_0010",Decimal(20000)),row("p3_0011",txt="2")]
        report=m.device_diagnostic_fields(rows,DEVICE,"inverter")
        self.assertEqual(len(report),19)
        self.assertEqual(report["p3_0004"]["value"],"SERIAL")
        self.assertEqual(report["p3_0008"]["value"],"0x210711851809")
        self.assertEqual(report["p3_0010"]["value"],"20000")
        self.assertEqual(report["p3_0146"]["value"],"99")
        self.assertIsNone(report["p3_0146"]["reference"])
        self.assertEqual(report["p3_0002"]["value"],"1")
        self.assertEqual(report["p3_0011"]["value"],"2")
        self.assertNotIn("p3_0122",report)
        self.assertEqual(m.device_diagnostic_fields([row("p3_0004",txt="WRONG")],DEVICE,"inverter")["p3_0004"]["state"],"invalid_value")

    def test_masks_preserve_high_bits_and_zero(self):
        records=[row("p3_0148",txt='{"raw":"0x0005","bits":[0,2]}'),
                 row("p3_0151",txt='{"raw":"0x00000000","bits":[]}'),
                 row("p3_0152",txt='{"raw":"0x8000000000000001","bits":[0,63]}')]
        report=m.device_diagnostic_fields(records,DEVICE,"inverter")
        self.assertEqual(report["p3_0148"]["active_bits"],[0,2])
        self.assertEqual(report["p3_0151"]["active_bits"],[])
        self.assertEqual(report["p3_0152"]["active_bits"],[0,63])
        self.assertEqual(report["p3_0152"]["value"],"0x8000000000000001")
        for txt in ('{"raw":"0x8000000000000001","bits":[0]}','{"raw":"0x01","bits":[0]}','{"raw":"0x0000000000000001","bits":[true]}'):
            bad=m.device_diagnostic_fields([row("p3_0152",txt=txt)],DEVICE,"inverter")["p3_0152"]
            self.assertEqual(bad["state"],"invalid_value")
            self.assertIsNone(bad["active_bits"])
            self.assertIsNone(bad["value"])

    def test_missing_stale_and_invalid_evidence(self):
        base=row("p3_0146",Decimal(2),age=121)
        archived=m.device_diagnostic_fields([base],DEVICE,"inverter")["p3_0146"]
        self.assertEqual(archived["state"],"archived")
        self.assertEqual(archived["reference"],"Normal")
        for changes in (dict(physical_verified=0),dict(binding_active=0),dict(binding_fc=4),
                        dict(binding_start=501),dict(age_seconds=-1),dict(evidence_poll_id=None),
                        dict(value_decimal=Decimal("2.5"))):
            bad=m.device_diagnostic_fields([base|changes],DEVICE,"inverter")["p3_0146"]
            self.assertIsNone(bad["value"])
            self.assertIsNone(bad["frame_id"])
        self.assertEqual(m.device_diagnostic_fields([base,base],DEVICE,"inverter")["p3_0146"]["state"],"ambiguous")
        self.assertEqual(m.device_diagnostic_fields([],DEVICE,"inverter")["p3_0146"]["state"],"missing")

    def test_bounded_latest_field_query_keeps_rejected_latest_records(self):
        fields=[{"id":7,"field_key":"p3_0004"},{"id":19,"field_key":"p3_0146"}]
        with patch.object(m,"rows",side_effect=[fields,[]]) as read:
            self.assertEqual(m.latest_modbus_fields(2,field_keys=("p3_0004","p3_0146")),[])
        sql,args=read.call_args.args
        self.assertEqual(args,(2,2,7,2,19,7,19))
        self.assertEqual(sql.count("ORDER BY observed_at_utc DESC LIMIT 1"),2)
        self.assertIn(" UNION ALL ",sql)
        self.assertNotIn("GROUP BY device_id,field_id",sql)
        # Qualification is applied to the newest row, not to candidate selection.
        candidate=sql.split("LEFT JOIN (SELECT * FROM",1)[1].split(") AS newest",1)[0]
        self.assertNotIn("quality='good'",candidate)

    def test_master_only_bms(self):
        with m.app.test_request_context("/api/v1/device/diagnostics?scope=bms"),patch.object(m,"parallel_selected_device",return_value=DEVICE),patch.object(m,"latest_modbus_fields",return_value=[row("p3_0122",txt="0000")]) as read:
            report=archive_modbus_routes.device_diagnostics().get_json()
        self.assertEqual(set(read.call_args.kwargs["field_keys"]),m.DEVICE_DIAGNOSTIC_BMS)
        self.assertEqual(set(report["fields"]),m.DEVICE_DIAGNOSTIC_BMS)
        self.assertEqual(report["fields"]["p3_0122"]["value"],"0x0000")
        self.assertFalse(report["physical_state_verified"])
        self.assertFalse(report["atomic_snapshot"])
        with m.app.test_request_context("/api/v1/device/diagnostics?scope=bms"),patch.object(m,"parallel_selected_device",return_value=DEVICE|dict(slot_no=2,device_key="deye_inverter_2")),patch.object(m,"latest_modbus_fields") as read:
            with self.assertRaises(NotFound):
                archive_modbus_routes.device_diagnostics()
            read.assert_not_called()


    def test_inverter_diagnostics_includes_derived_losses_without_altering_fields(self):
        sample = [
            row("p3_0004", txt="SERIAL"),
            dict(field_key="p3_0195", binding_active=1, physical_verified=1, unit="W",
                 value_decimal=Decimal("84"), value_text=None, observed_at_utc=datetime(2026, 12, 21),
                 age_seconds=5, evidence_frame_id=99, evidence_poll_id=88),
            dict(field_key="p3_0142", binding_active=1, physical_verified=1, unit="kWh",
                 value_decimal=Decimal("1.9"), value_text=None, observed_at_utc=datetime(2026, 12, 21),
                 age_seconds=5, evidence_frame_id=98, evidence_poll_id=88),
        ]
        with m.app.test_request_context("/api/v1/device/diagnostics?scope=inverter"), \
             patch.object(m, "parallel_selected_device", return_value=DEVICE), \
             patch.object(m, "latest_modbus_fields", return_value=sample) as read:
            report = archive_modbus_routes.device_diagnostics().get_json()
        self.assertEqual(len(report["fields"]), 19)
        self.assertIn("p3_0195", read.call_args.kwargs["field_keys"])
        self.assertIn("p3_0142", read.call_args.kwargs["field_keys"])
        self.assertEqual(report["derived_losses"]["p3_0195"]["value"], 84.0)
        # Without the cumulative totals the device's own daily field is not shown (it is reset on Deye No.2).
        self.assertEqual(report["derived_losses"]["p3_0142"]["state"], "missing")
        self.assertEqual(report["derived_losses"]["p3_0142"]["device_daily_value"], 1.9)
        self.assertEqual(report["derived_losses"]["p3_0143"]["state"], "missing")

    def test_daily_losses_are_the_balance_change_since_midnight(self):
        def total(key, value):
            return dict(field_key=key, binding_active=1, physical_verified=1, unit="kWh",
                        value_decimal=Decimal(value), value_text=None, observed_at_utc=datetime(2026, 12, 27, 18),
                        age_seconds=5, evidence_frame_id=98, evidence_poll_id=88)
        now = {"p3_0141": "16910.0", "p3_0134": "1741.5", "p3_0129": "3000.0", "p3_0139": "57.5",
               "p3_0137": "19046.5", "p3_0135": "18.4", "p3_0128": "3861.5"}
        midnight = {"pv_energy_total": "16905.2", "grid_import_total": "1713.5", "battery_discharge_total": "2995.0",
                    "generator_energy_total": "57.5", "load_energy_total": "19010.0", "grid_export_total": "18.4",
                    "battery_charge_total": "3861.0"}
        sample = [row("p3_0004", txt="SERIAL"),
                  dict(total("p3_0142", "0.3"))] + [total(k, v) for k, v in now.items()]
        start = datetime(2026, 12, 26, 22)

        def one(sql, params):
            self.assertEqual(params[1], start)
            stamp = start.replace(day=26, hour=21, minute=59, second=40) if "DESC" in sql else start.replace(second=30)
            return {"at": stamp, "value": Decimal(midnight[params[3]])}
        with m.app.test_request_context("/api/v1/device/diagnostics?scope=inverter"), \
             patch.object(m, "parallel_selected_device", return_value=DEVICE), \
             patch.object(m, "latest_modbus_fields", return_value=sample), \
             patch.object(m, "one", side_effect=one):
            loss = archive_modbus_routes.device_diagnostics().get_json()["derived_losses"]["p3_0142"]
        # in: PV 4.8 + import 28.0 + discharge 5.0 + generator 0 = 37.8; out: load 36.5 + export 0 + charge 0.5 = 37.0
        self.assertEqual(loss["state"], "available")
        self.assertEqual(loss["source"], "total_counter_delta_from_midnight")
        self.assertAlmostEqual(loss["value"], 0.8, places=3)
        self.assertEqual(loss["device_daily_value"], 0.3)
        self.assertEqual(loss["kyiv_day"], "2026-12-27")
        with m.app.test_request_context("/api/v1/device/diagnostics?scope=inverter"), \
             patch.object(m, "parallel_selected_device", return_value=DEVICE), \
             patch.object(m, "latest_modbus_fields", return_value=sample), \
             patch.object(m, "one", return_value=None):
            gone = archive_modbus_routes.device_diagnostics().get_json()["derived_losses"]["p3_0142"]
        self.assertEqual(gone["state"], "missing")


if __name__=="__main__":
    unittest.main()
