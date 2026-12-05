"""Full catalog coverage, bounded discovery and archive contract."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from time import monotonic

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy"/"rakurs"))
from standalone import full_register_scan as scan
from standalone.register_decoder import plan_candidate_reads

class FullRegisterScanTests(unittest.TestCase):
    def test_catalog_and_disjoint_complete_plan(self):
        path=ROOT/"deploy/rakurs/standalone/static/register-reference-v1053.json"
        addresses={r["address"] for r in json.loads(path.read_text())["entries"]}
        self.assertEqual(len(addresses),1280)
        self.assertEqual(scan.catalog_addresses(),addresses)
        core={a for g in plan_candidate_reads()["requests"] if g["function_code"]==3
              for a in range(g["start_address"],g["start_address"]+g["register_count"])}
        extra=set()
        for start,count in scan.supplemental_plan():
            self.assertTrue(1<=count<=8)
            block=set(range(start,start+count))
            self.assertFalse(extra & block)
            extra.update(block)
        self.assertFalse(core & extra)
        self.assertEqual((core|extra)&addresses,addresses)
    def test_latest_raw_query_uses_catalog_and_physical_sources(self):
        from standalone import app
        with patch.object(app,"rows",return_value=[]) as query:
            self.assertEqual(app.latest_raw_register_rows(2),[])
        sql,(catalog,device)=query.call_args.args
        self.assertEqual(device,2)
        self.assertIn("JOIN LATERAL",sql)
        self.assertIn("r.quality='good'",sql)
        self.assertIn("'rakurs_poll_worker','rakurs_full_scan'",sql)
        self.assertEqual({r["address"] for r in json.loads(catalog) if r["fc"]==3},
                         scan.catalog_addresses() | {a for g in plan_candidate_reads()["requests"]
                         if g["function_code"]==3 for a in range(g["start_address"],g["start_address"]+g["register_count"])})
    def test_atomic_layout_and_priority(self):
        path=ROOT/"deploy/rakurs/modbus_full_catalog.json"
        fields=json.loads(path.read_text())["field_definitions"]
        catalog=scan.catalog_addresses()
        for f in fields:
            for layout in f["register_sets"]:
                if len(layout)<2:continue
                start=min(layout);count=max(layout)-start+1
                if count<=8 and set(range(start,start+count))<=catalog:
                    self.assertIn((start,count),scan.ATOMIC_SPANS)
        self.assertEqual(scan.PRIORITY,((0,8),(11,8),(19,2),(586,2),(672,4),
                                       (500,1),(552,7),(102,1),(590,5),(220,2),(529,7),(536,6),(210,8),(218,2)))
        for address in (586,587,590,591,594,672,673,674,675,102):
            self.assertTrue(any(start<=address<start+count for start,count in scan.PRIORITY))
        self.assertTrue(all(set(range(a,a+n))<=catalog for a,n in scan.ATOMIC_SPANS))
    def test_exact_power_snapshot_allowlist(self):
        from standalone.poll_worker import make_read, POWER_SNAPSHOT_SPANS
        from standalone.modbus_wire import verify_read, crc16
        import struct
        self.assertEqual(set(scan.POWER_PRIORITY),POWER_SNAPSHOT_SPANS)
        for start,count in scan.POWER_PRIORITY:
            with self.assertRaises(ValueError):
                make_read("rtu_tcp",1,3,start,count)
            request=make_read("rtu_tcp",1,3,start,count,power_snapshot=True)
            words=list(range(count))
            raw=bytes([1,3,count*2])+struct.pack(">"+"H"*count,*words)
            response=raw+crc16(raw).to_bytes(2,"little")
            verify_read(transport="gateway",wire_format="rtu",slave=1,fc=3,
                        address=start,count=count,status="ok",request=request,
                        response=response,words=words,bits=[])
        for start,count,fc in ((604,104,3),(650,11,3),(604,105,4),(0,125,3)):
            with self.assertRaises(ValueError):
                make_read("rtu_tcp",1,fc,start,count,power_snapshot=True)

    def test_power_snapshot_probe_rtu_and_tcp(self):
        import struct
        from standalone import poll_worker as worker
        from standalone.modbus_wire import crc16
        class Socket:
            def __init__(self,transport):
                self.transport=transport
                self.reply=b""
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def settimeout(self,value): pass
            def sendall(self,request):
                pdu=bytes([3,210])+struct.pack(">"+"H"*105,*range(105))
                if self.transport=="rtu_tcp":
                    raw=bytes([1])+pdu
                    self.reply=raw+crc16(raw).to_bytes(2,"little")
                else:
                    self.reply=request[:4]+struct.pack(">H",len(pdu)+1)+bytes([1])+pdu
            def recv(self,n):
                value,self.reply=self.reply[:n],self.reply[n:]
                return value
        for transport in ("rtu_tcp","modbus_tcp"):
            device=dict(device_key="deye_inverter_1",gateway_ip="192.168.89.106",
                gateway_port=50006,transport=transport,slave_id=1,timeout_ms=2500,
                function_code=3,register_address=604,register_count=105,power_snapshot=True)
            with patch.dict(os.environ,{"RAKURS_ALLOWED_GATEWAY_IPS":"192.168.89.106"}),patch.object(worker.socket,"create_connection",return_value=Socket(transport)):
                result=worker.poll_probe(device)
                self.assertEqual(result["quality"],"good")
                self.assertEqual(result["frames"][0]["words"],list(range(105)))

    def test_raw_bit_changes(self):
        from standalone.raw_register_events import changed_bits
        self.assertEqual(changed_bits(0b1001,0b0110),([1,2],[0,3]))
        self.assertEqual(changed_bits(65535,65535),([],[]))
        with self.assertRaises(ValueError):changed_bits(-1,0)
    def test_split_and_singleton_retry(self):
        state=scan.Sweep()
        state.queue.clear()
        state.result(100,8,"exception",2,10)
        self.assertEqual(list(state.queue),[(100,4,10),(104,4,10)])
        state.queue.clear()
        state.result(100,1,"timeout",None,10)
        self.assertIsNone(state.next(11))
        self.assertEqual(state.next(10+scan.RETRY_SECONDS),(100,1))
        state.result(100,1,"ok",None,4000)
        self.assertIn(100,state.observed)
    def test_fair_priority_and_configuration_coverage(self):
        state=scan.Sweep()
        configs=set()
        for cycle in range(20):
            groups=list(state.priority_cycle(cycle*60))
            self.assertEqual(groups[:len(scan.FAST)],list(scan.FAST))
            configs.update(groups[len(scan.FAST):len(scan.FAST)+2])
        self.assertTrue(set(scan.CONFIG_SPANS)<=configs|set(scan.FAST))
        from standalone.commission_v88_bulk import definitions
        spans=scan.FAST+scan.CONFIG_SPANS
        for field in definitions():
            if int(field["field_key"].split("_")[1])<=112:
                self.assertTrue(any(a<=min(field["addresses"]) and max(field["addresses"])<a+n for a,n in spans),field["field_key"])
        self.assertTrue(any(a<=20 and a+n>=22 for a,n in scan.FAST))
        self.assertEqual(scan.FAST[3],(604,105))
        state.queue.clear()
        state.result(10000,8,"timeout",None,10)
        self.assertEqual(list(state.queue),[(10000,8,10+scan.EXTENDED_RETRY_SECONDS)])
        self.assertIsNone(state.next(11,extended=True))
        state.queue.append((100,8,0))
        self.assertEqual(state.next(11,extended=False),(100,8))

    def test_coherent_battery_normal_read_and_adjacent_priority(self):
        from standalone.poll_worker import make_read,POWER_SNAPSHOT_SPANS
        from standalone.modbus_wire import verify_read,crc16
        from standalone.review_v90_energy_balance import battery_row
        from datetime import datetime
        import struct
        group=scan.COHERENT_BATTERY
        self.assertEqual(group,(587,8))
        self.assertNotIn(group,POWER_SNAPSHOT_SPANS)
        self.assertEqual(scan.FAST[3:5],((604,105),group))
        self.assertTrue({587,588,590,591,594}<=set(range(group[0],sum(group))))
        req=make_read("rtu_tcp",1,3,*group)
        words=[5200,96,0,857,25,0,0,1748]
        response=bytes([1,3,16])+struct.pack(">8H",*words)
        response+=crc16(response).to_bytes(2,"little")
        verify_read(transport="gateway",wire_format="rtu",slave=1,fc=3,address=587,count=8,
                    status="ok",request=req,response=response,words=words,bits=[])
        row=battery_row(dict(start_address=587,words=words,frame_id=1,captured_at_utc=datetime(2026,12,5)))
        self.assertEqual((row["volts"],row["soc"],row["power_w"]),(52,96,857))
        self.assertAlmostEqual(row["vi_sum_w"],52*17.73)
        self.assertIn((590,5),scan.SLOW)
        state=scan.Sweep()
        state.priority_after[group]=60
        self.assertNotIn(group,state.priority_cycle(1))
        self.assertIn((590,5),state.priority_cycle(1))
        self.assertIn(group,state.priority_cycle(60))

    def test_no_approval_or_cancel_no_hardware(self):
        with patch.dict(os.environ,{"RAKURS_FULL_REGISTER_SCAN_APPROVED":"NO"}),patch.object(scan,"poll_probe") as probe:
            self.assertIsNone(scan.capture_supplemental(None,{},deadline=monotonic()+30,permit=lambda:True))
            probe.assert_not_called()
        device=dict(id=1,device_key="deye_inverter_1",gateway_ip="192.168.89.106",
                    gateway_port=50006,transport="rtu_tcp",slave_id=1,timeout_ms=2500)
        with patch.dict(os.environ,{"RAKURS_FULL_REGISTER_SCAN_APPROVED":"YES","RAKURS_POLL_COMMISSIONED":"YES","RAKURS_RAW_GROUP_CAPTURE_APPROVED":"YES"}),patch.object(scan,"poll_probe") as probe:
            report=scan.capture_supplemental(None,device,deadline=monotonic()+30,permit=lambda:False)
            self.assertEqual(report["attempted_groups"],0)
            probe.assert_not_called()
    def test_real_only_read_and_archive(self):
        scan._STATES.clear()
        device=dict(id=1,device_key="deye_inverter_1",gateway_ip="192.168.89.106",
                    gateway_port=50006,transport="rtu_tcp",slave_id=1,timeout_ms=2500)
        def probe(cfg):
            self.assertEqual(cfg["function_code"],3)
            self.assertLessEqual(cfg["register_count"],8)
            return dict(device_key=device["device_key"],slave_id=1,quality="good",
                        frames=[dict(status="ok",function_code=3,start_address=cfg["register_address"],
                            requested_count=cfg["register_count"])],fields=[],signals=[])
        with patch.dict(os.environ,{"RAKURS_FULL_REGISTER_SCAN_APPROVED":"YES","RAKURS_POLL_COMMISSIONED":"YES","RAKURS_RAW_GROUP_CAPTURE_APPROVED":"YES"}),patch.object(scan,"ready_devices",return_value=[device]),patch.object(scan,"poll_probe",side_effect=probe),patch.object(scan,"persist",return_value={"status":"saved"}) as persist,patch.object(scan,"MAX_REQUESTS",2):
            report=scan.capture_supplemental(None,device,deadline=monotonic()+30,permit=lambda:True)
            self.assertEqual(report["saved_groups"],2)
            self.assertEqual(persist.call_count,2)
            self.assertTrue(all(c.args[1]["ingest_source"]==scan.SOURCE for c in persist.call_args_list))

if __name__=="__main__":
    unittest.main()
