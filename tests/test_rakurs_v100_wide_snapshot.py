"""Offline verification of both physical paired archive formats."""
import copy
from datetime import datetime, timedelta
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import paired_snapshot as ps
from standalone.modbus_wire import crc16


def fixture(wide):
    now=datetime(2026,12,7,12,0,5)
    batch=("v100p_" if wide else "v96p_")+"a"*32
    order=ps.WIDE_ORDER if wide else ps.ORDER
    devices=[dict(id=d,slot_no=d,kind="inverter",member_verified=1,
                  transport_verified=1,serial_number=f"serial-{d}",
                  device_key=f"deye-{d}",modbus_address=d) for d in (1,2)]
    frames=[]; raw=[]; evidence=[]
    values={"p3_0154":52,"p3_0155":75,"p3_0156":1000,"p3_0160":20,
            "p3_0119":40,"p3_0211":3000,"p3_0184":500,"p3_0220":1500}
    for i,(did,address,count) in enumerate(order,1):
        stamp=now-timedelta(seconds=4)+timedelta(milliseconds=400*i)
        req=struct.pack(">BBHH",did,3,address,count)
        req+=crc16(req).to_bytes(2,"little")
        words=list(range(count))
        reply=bytes((did,3,count*2))+struct.pack(">"+"H"*count,*words)
        reply+=crc16(reply).to_bytes(2,"little")
        frame=dict(poll_uid=f"{batch}_{i:02d}",frame_id=i,poll_id=i,device_id=did,
                   serial_number=f"serial-{did}",slave_id=did,transport="gateway",
                   quality="good",ingest_source=ps.SOURCE,captured_at_utc=stamp,
                   function_code=3,start_address=address,requested_count=count,
                   status="ok",request_bytes=req,response_bytes=reply)
        frame.update(poll_status='complete', request_count=1, response_count=1, exception_count=0)
        frames.append(frame)
        for j,w in enumerate(words):
            raw.append(dict(frame_id=i,poll_id=i,device_id=did,register_address=address+j,
                            raw_uint16=w,observed_at_utc=stamp,function_code=3,
                            quality="good",ingest_source=ps.SOURCE))
        for key,val in values.items():
            old,unit=ps.FIELD_LAYOUT[key]
            expected=584 if wide and old!=210 else old
            if expected!=address or (key=="p3_0119" and did!=1):
                continue
            evidence.append(dict(frame_id=i,poll_id=i,device_id=did,observed_at_utc=stamp,
                                 mapping_revision="b"*64,field_key=key,unit=unit,
                                 value_decimal=val,quality="good",ingest_source=ps.DECODER,
                                 signal_key="grid_power" if key=="p3_0184" else None))
    return devices,batch,frames,raw,evidence,now


class WideSnapshotTest(unittest.TestCase):
    def test_both_formats_exact_wire_and_evidence(self):
        for wide in (False,True):
            with self.subTest(wide=wide):
                args=fixture(wide)
                result=ps.build_report(*args)
                self.assertEqual(result["state"],"available")
                self.assertTrue(result["wire_verified"])
                self.assertFalse(result["aggregation_verified"])
                self.assertEqual(len(result["frame_ids"]),4 if wide else 8)
                self.assertEqual(result["battery"]["bms_current_a"],40)
                self.assertEqual(result["provisional_balance"]["state"],"available")
                self.assertEqual(result["provisional_balance"]["grid_source"],"native_grid_report")
                if wide:
                    self.assertEqual(result["core_span_seconds"],0.4)
                    self.assertEqual(result["provisional_balance"]["span_seconds"],0.4)
                    for d in result["devices"]:
                        f=d["fields"]
                        self.assertEqual(len({f[k]["frame_id"] for k in ("p3_0155","p3_0156","p3_0184","p3_0211","p3_0220")}),1)

    def test_projected_telemetry_and_derived_acceptance(self):
        from standalone import site_measurement
        import json
        import manual_rakurs_v173_derived as live
        devices,batch,frames,raw,evidence,now=fixture(True)
        for d in devices:
            d["device_key"]="deye_inverter_"+str(d["id"])
        # Fill only the missing core-frame evidence, preserving the fixture's
        # real wire envelopes. MASTER and secondary GEN/CT deliberately differ.
        for slot in (1,2):
            template=next(r for r in evidence if r["device_id"]==slot and r["frame_id"]==slot)
            for key,(start,unit) in {**ps.FIELD_LAYOUT,**site_measurement.evidence_layout()}.items():
                if start==210 or (slot==2 and key=="p3_0153"):
                    continue
                if any(r["device_id"]==slot and r["field_key"]==key for r in evidence):
                    continue
                value={"p3_0219":slot*200,"p3_0179":-slot*300,"p3_0181":-10,"p3_0221":0}.get(key,2)
                evidence.append(dict(template,field_key=key,unit=unit,value_decimal=value,signal_key=None))
        p=ps.build_report(devices,batch,frames,raw,evidence,now,site_fields=True)
        p["core_state"]="available"
        core=ps.coherent_core(p)
        topology=json.loads((Path(__file__).resolve().parents[1]/"deploy/rakurs/standalone/pv_topology.example.json").read_text())
        response=dict(data_source="mysql",paired_snapshot=p,
            devices=[dict(slot_no=d["id"],values=core[d["device_key"]]) for d in devices],
            site_measurement=site_measurement.build(p,topology))
        data=json.loads(json.dumps(response,default=str))
        totals,tracks=live.validate(data,site=True)
        self.assertEqual(totals["generator_power"],live.D("0.2"))
        self.assertEqual(tracks[1,1][0],0)
        self.assertNotIn("p3_0153",p["devices"][1]["fields"])
        data["devices"][0]["values"]["battery_soc"]["frame_id"]=3
        with self.assertRaisesRegex(ValueError,"core battery_soc"):
            live.validate(data)
        evidence[0]["quality"]="bad"
        for row in evidence:
            if row["field_key"]=="p3_0225":
                row["observed_at_utc"]+=timedelta(microseconds=1)
        result=ps.build_report(devices,batch,frames,raw,evidence,now)
        self.assertNotIn("p3_0225",result["devices"][0]["fields"])
        self.assertIn("p3_0196",result["devices"][1]["fields"])

    def test_incomplete_or_wrong_layout_rejected(self):
        devices,batch,frames,raw,evidence,now=fixture(True)
        self.assertEqual(ps.build_report(devices,batch,frames[:-1],raw,evidence,now)["state"],"incomplete_batch")
        frames[0]["requested_count"]=122
        self.assertEqual(ps.build_report(devices,batch,frames,raw,evidence,now)["state"],"invalid_batch_layout")

    def test_crc_corruption_rejected(self):
        args=fixture(True)
        args[2][0]["response_bytes"]=args[2][0]["response_bytes"][:-1]+bytes([args[2][0]["response_bytes"][-1]^1])
        self.assertEqual(ps.build_report(*args)["state"],"wire_verification_failed")

    def test_no_fallback_to_older_batch(self):
        devices,batch,frames,raw,evidence,now=fixture(True)
        calls=[]
        def query(sql,params):
            calls.append(sql)
            if len(calls)==1:
                return [{"poll_uid":frames[0]["poll_uid"]}]
            if len(calls)==2:
                self.assertEqual(len(params),4)
                return frames[:1]
            raise AssertionError("incomplete latest batch must not trigger more SQL")
        result=ps.load_paired_snapshot(query,devices,now)
        self.assertEqual(result["state"],"incomplete_batch")
        self.assertEqual(len(calls),2)

    def test_loader_exact_layout_sizes(self):
        for wide in (False,True):
            devices,batch,frames,raw,evidence,now=fixture(wide)
            calls=[]
            def query(sql,params):
                calls.append(sql)
                if len(calls)==1:
                    return [{"poll_uid":frames[-1]["poll_uid"]}]
                if len(calls)==2:
                    self.assertEqual(len(params),4 if wide else 8)
                    return frames
                if len(calls)==3:
                    self.assertIn("LIMIT "+str(len(raw)+1),sql)
                    return raw
                return evidence
            result=ps.load_paired_snapshot(query,devices,now)
            self.assertEqual(result["state"],"available")
            self.assertEqual(len(calls),4)

    def test_missing_evidence_never_backfilled(self):
        args=list(fixture(True))
        args[4]=[r for r in args[4] if not (r["field_key"]=="p3_0220" and r["device_id"]==2)]
        result=ps.build_report(*args)
        self.assertNotIn("p3_0220",result["devices"][1]["fields"])
        self.assertEqual(result["provisional_balance"]["state"],"unavailable")


if __name__=="__main__":
    unittest.main(verbosity=2)
