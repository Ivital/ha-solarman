"""Coherent snapshot provenance and strict no-fallback regression tests."""
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy"/"rakurs"))
from standalone import paired_snapshot as ps
from standalone.modbus_wire import crc16

BATCH="v96p_"+"a"*32
NOW=datetime(2026,12,6,11,8,0)


def wire(body):
    return body+crc16(body).to_bytes(2,"little")


def fixture():
    devices=[dict(id=n,slot_no=n,modbus_address=n,kind="inverter",
                  member_verified=1,transport_verified=1,serial_number=f"SERIAL{n}",
                  device_key=f"deye_inverter_{n}") for n in (1,2)]
    frames=[]
    raw=[]
    for n,(did,address,count) in enumerate(ps.ORDER,1):
        stamp=NOW-timedelta(seconds=4)+timedelta(milliseconds=350*n)
        frame=dict(poll_uid=f"{BATCH}_{n:02d}",frame_id=n,poll_id=n+100,
                   device_id=did,serial_number=f"SERIAL{did}",slave_id=did,
                   transport="gateway",quality="good",ingest_source=ps.SOURCE,
                   captured_at_utc=stamp,function_code=3,start_address=address,
                   requested_count=count,status="ok",
                   request_bytes=wire(bytes([did,3])+address.to_bytes(2,"big")+count.to_bytes(2,"big")),
                   response_bytes=wire(bytes([did,3,count*2])+bytes(count*2)))
        frame.update(poll_status='complete', request_count=1, response_count=1, exception_count=0)
        frames.append(frame)
        for a in range(address,address+count):
            raw.append(dict(frame_id=n,poll_id=n+100,device_id=did,register_address=a,
                            raw_uint16=0,observed_at_utc=stamp,function_code=3,
                            quality="good",ingest_source=ps.SOURCE))
    evidence=[]
    def add(did,key,value,signal=None):
        address,unit=ps.FIELD_LAYOUT[key]
        frame=next(f for f in frames if f["device_id"]==did and f["start_address"]==address)
        evidence.append(dict(frame_id=frame["frame_id"],poll_id=frame["poll_id"],device_id=did,
                             observed_at_utc=frame["captured_at_utc"],mapping_revision="b"*64,
                             field_key=key,unit=unit,value_decimal=Decimal(value),quality="good",
                             ingest_source=ps.DECODER,signal_key=signal))
    for did in (1,2):
        add(did,"p3_0154",52)
        add(did,"p3_0160",10*did)
        add(did,"p3_0156",520*did)
        add(did,"p3_0220",1000+1000*did,"pv_power")
        add(did,"p3_0211",3000 if did==1 else 3200)
        add(did,"p3_0184",200 if did==1 else -100,"grid_power")
    add(1,"p3_0119",29)
    return devices,frames,raw,evidence


class PairedSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.devices,self.frames,self.raw,self.evidence=fixture()

    def build(self,now=NOW):
        return ps.build_report(self.devices,BATCH,self.frames,self.raw,self.evidence,now)

    def test_complete_wire_batch_and_exact_calculation(self):
        out=self.build()
        self.assertEqual(out["state"],"available")
        self.assertTrue(out["wire_verified"])
        self.assertFalse(out["aggregation_verified"])
        self.assertEqual(out["frame_ids"],list(range(1,9)))
        self.assertEqual(out["span_seconds"],2.45)
        self.assertEqual(out["battery"]["current_a"],30)
        self.assertEqual(out["battery"]["power_w"],1560)
        self.assertEqual(out["battery"]["bms_residual_a"],-1)
        b=out["provisional_balance"]
        self.assertEqual(b["state"],"available")
        self.assertTrue(b["estimated"])
        self.assertFalse(b["physical_verified"])
        self.assertEqual(b["grid_source"],"native_grid_report")
        self.assertEqual(b["incoming"],Decimal("6.66"))
        self.assertEqual(b["outgoing"],Decimal("6.2"))
        self.assertEqual(b["residual"],Decimal(".46"))
        self.assertTrue(b["review"])

    def test_topology_balance_master_gen_and_master_ct_only(self):
        fields={1:{},2:{}}
        for slot in (1,2):
            for key,v in (("p3_0220",2000),("p3_0211",3500),("p3_0156",500)):
                fields[slot][key]={"value":Decimal(v)}
            fields[slot]["p3_0184"]={"value":Decimal(500),"signal_key":"grid_power"}
        fields[1]["p3_0219"]={"value":Decimal(1000)}
        fields[2]["p3_0219"]={"value":Decimal(9000)}
        fields[1]["p3_0179"]={"value":Decimal(1000)}
        fields[2]["p3_0179"]={"value":Decimal(8000)}
        r=ps.topology_balance(fields,NOW,NOW)
        self.assertFalse(r["physical_verified"])
        self.assertFalse(r["sign_verified"])
        for mode in ("native","master_ct"):
            s=r["scenarios"][mode]
            self.assertEqual(s["totals"]["generator_power"],1)
            self.assertEqual(s["totals"]["grid_power"],1)
            self.assertEqual(s["incoming"],7)
            self.assertEqual(s["residual"],0)
        fields[1]["p3_0219"]["value"]=Decimal(-1000)
        self.assertEqual(ps.topology_balance(fields,NOW,NOW)["scenarios"]["master_ct"]["outgoing"],8)
        del fields[1]["p3_0219"]
        self.assertEqual(ps.topology_balance(fields,NOW,NOW)["reason"],"missing_or_invalid_master_gen")

    def test_ct_only_legacy_sum_rejected_and_no_slave_fallback(self):
        fields={i:{k:{"value":Decimal(0)} for k in ("p3_0220","p3_0211","p3_0156","p3_0179","p3_0219")} for i in (1,2)}
        self.assertEqual(ps.provisional_balance(fields,NOW,NOW)["reason"],"external_ct_requires_master_policy")
        del fields[1]["p3_0179"]
        r=ps.topology_balance(fields,NOW,NOW)
        self.assertEqual(r["scenarios"]["master_ct"]["state"],"unavailable")
        self.assertEqual(r["scenarios"]["native"]["state"],"unavailable")

    def test_partial_wrong_sequence_or_wrong_device_rejected(self):
        self.frames.pop()
        self.assertEqual(self.build()["state"],"incomplete_batch")
        self.devices,self.frames,self.raw,self.evidence=fixture()
        self.frames[0]["poll_uid"]=self.frames[1]["poll_uid"]
        self.assertEqual(self.build()["state"],"invalid_batch_identity")
        self.devices,self.frames,self.raw,self.evidence=fixture()
        self.frames[0]["slave_id"]=2
        self.assertEqual(self.build()["state"],"wire_verification_failed")

    def test_wire_crc_and_metadata_rejection(self):
        self.frames[0]["response_bytes"]=self.frames[0]["response_bytes"][:-1]+b"\\xff"
        self.assertEqual(self.build()["state"],"wire_verification_failed")
        self.devices,self.frames,self.raw,self.evidence=fixture()
        self.raw[0]["observed_at_utc"]+=timedelta(microseconds=1)
        self.assertEqual(self.build()["state"],"wire_verification_failed")
        self.devices,self.frames,self.raw,self.evidence=fixture()
        self.raw.pop()
        self.assertEqual(self.build()["state"],"wire_verification_failed")

    def test_stale_and_unsynchronized_rejected(self):
        self.assertEqual(self.build(NOW+timedelta(seconds=121))["state"],"stale_or_invalid_time")
        for f in self.frames[1:]:
            f["captured_at_utc"]+=timedelta(seconds=3)
        self.assertEqual(self.build(NOW+timedelta(seconds=4))["state"],"unaligned_batch")

    def test_missing_bms_never_becomes_zero(self):
        self.evidence=[e for e in self.evidence if e["field_key"]!="p3_0119"]
        out=self.build()
        self.assertIsNone(out["battery"]["bms_current_a"])
        self.assertIsNone(out["battery"]["bms_residual_a"])

    def test_no_latest_per_field_or_incompatible_frame_fallback(self):
        item=next(e for e in self.evidence if e["device_id"]==2 and e["field_key"]=="p3_0211")
        item["observed_at_utc"]-=timedelta(seconds=1)
        out=self.build()
        self.assertEqual(out["provisional_balance"]["state"],"unavailable")
        self.assertNotIn("p3_0211",out["devices"][1]["fields"])
        self.devices,self.frames,self.raw,self.evidence=fixture()
        item=next(e for e in self.evidence if e["device_id"]==2 and e["field_key"]=="p3_0211")
        item.update(frame_id=6,poll_id=106,observed_at_utc=self.frames[5]["captured_at_utc"])
        self.assertEqual(self.build()["provisional_balance"]["state"],"unavailable")

    def test_mixed_grid_sources_never_combined(self):
        item=next(e for e in self.evidence if e["device_id"]==2 and e["field_key"]=="p3_0184")
        item.update(field_key="p3_0179",signal_key=None)
        self.assertEqual(self.build()["provisional_balance"]["reason"],"mixed_grid_sources")

    def test_duplicate_evidence_and_unverified_identity(self):
        self.evidence.append(deepcopy(self.evidence[0]))
        self.assertEqual(self.build()["state"],"duplicate_field_evidence")
        self.devices[0]["member_verified"]=0
        self.assertEqual(self.build()["state"],"unverified_pair")

    def test_explicit_completed_batch_identity_does_not_change_live_discovery(self):
        uid="v100p_"+"c"*32+"_04"
        query=MagicMock(return_value=[])
        r=ps.load_paired_snapshot(query,self.devices,NOW,batch_uid=uid,site_fields=True)
        self.assertEqual(r["state"],"incomplete_batch")
        self.assertEqual(query.call_count,1)
        self.assertEqual(query.call_args.args[1],tuple(uid[:-2]+f"{n:02d}" for n in range(1,5)))
        query.reset_mock()
        self.assertEqual(ps.load_paired_snapshot(query,self.devices,NOW,batch_uid=uid[:-2]+"01")["state"],"invalid_completed_batch_uid")
        query.assert_not_called()

    def test_bounded_queries_and_no_older_batch_substitution(self):
        q=MagicMock(side_effect=[[{"poll_uid":BATCH+"_08"}],self.frames,self.raw,self.evidence])
        self.assertEqual(ps.load_paired_snapshot(q,self.devices,NOW)["state"],"available")
        self.assertEqual(q.call_count,4)
        self.assertIn("FORCE INDEX (ix_modbus_poll_device_time)",q.call_args_list[0].args[0])
        self.assertEqual(q.call_args_list[0].args[1][:2],(1,2))
        self.assertIn("FORCE INDEX (fk_decoder_evidence_frame)",q.call_args_list[3].args[0])
        self.assertIn("STRAIGHT_JOIN rakurs_decoder_bindings",q.call_args_list[3].args[0])
        self.assertEqual(q.call_args_list[1].args[1],tuple(f"{BATCH}_{n:02d}" for n in range(1,9)))
        self.assertIn("b.mapping_revision=e.mapping_revision",q.call_args_list[3].args[0])
        self.assertIn("b.enabled=1",q.call_args_list[3].args[0])
        q=MagicMock(side_effect=[[{"poll_uid":BATCH+"_03"}],self.frames[:3]])
        self.assertEqual(ps.load_paired_snapshot(q,self.devices,NOW)["state"],"incomplete_batch")
        self.assertEqual(q.call_count,2)

    def test_existing_endpoint_opt_in(self):
        from standalone import app as web, parallel_blueprint as parallel_routes
        from test_rakurs_v132_coherent_snapshot import report
        old_stamp=NOW-timedelta(seconds=12)
        old=[dict(device_key=d["device_key"],signal_key=key,
                  observed_at_utc=old_stamp,value_decimal=Decimal("999"),
                  quality="good",ingest_source=ps.DECODER)
             for d in self.devices for key in ps.CORE_KEYS]
        valid=report()
        with patch.object(web,"parallel_registered_devices",return_value=self.devices), \
             patch.object(web,"describe_topology",return_value={"devices":self.devices}), \
             patch.object(web,"parallel_latest_batch",return_value=old), \
             patch.object(web,"cached_read",side_effect=lambda _k,_t,load:load()), \
             patch.object(ps,"load_paired_snapshot",return_value=valid) as loader:
            with web.app.test_request_context("/api/v1/parallel/snapshot"):
                result=parallel_routes.parallel_snapshot().get_json()
                self.assertNotIn("paired_snapshot",result)
                self.assertEqual(result["devices"][0]["values"]["battery_soc"]["value_decimal"],"999")
                loader.assert_not_called()
            with web.app.test_request_context("/api/v1/parallel/snapshot?paired=1"):
                result=parallel_routes.parallel_snapshot().get_json()
                pair=result["paired_snapshot"]
                self.assertEqual(pair["state"],"available")
                self.assertEqual(pair["core_state"],"available")
                self.assertEqual(pair["batch_id"],valid["batch_id"])
                loader.assert_called_once()
                for i,d in enumerate(result["devices"]):
                    self.assertEqual(set(d["values"]),set(ps.CORE_KEYS))
                    self.assertEqual(d["values"]["battery_soc"]["value_decimal"],"73")
                    self.assertEqual(d["independent_core"]["battery_soc"]["value_decimal"],"999")
                    self.assertEqual({v["frame_id"] for v in d["values"].values()},{10+i})
                    self.assertEqual({v["paired_batch_id"] for v in d["values"].values()},{pair["batch_id"]})
                    self.assertEqual(len({v["observed_at_utc"] for v in d["values"].values()}),1)

            loader.reset_mock()
            loader.return_value=ps.unavailable("incomplete_batch",valid["batch_id"])
            with patch("time.sleep") as pause:
                with web.app.test_request_context("/api/v1/parallel/snapshot?paired=1"):
                    result=parallel_routes.parallel_snapshot().get_json()
                self.assertEqual(result["paired_snapshot"]["state"],"incomplete_batch")
                self.assertEqual(result["paired_snapshot"]["core_state"],"unavailable")
                self.assertEqual(loader.call_count,6)
                self.assertEqual(pause.call_count,5)
                for d in result["devices"]:
                    self.assertFalse(set(d["values"]) & set(ps.CORE_KEYS))
                    self.assertEqual(set(d["independent_core"]),set(ps.CORE_KEYS))


if __name__=="__main__":
    unittest.main()
