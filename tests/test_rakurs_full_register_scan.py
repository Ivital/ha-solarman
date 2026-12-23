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

    def test_wide_paired_allowlist_is_separate_and_exact(self):
        import struct
        from standalone import poll_worker as worker
        from standalone.modbus_wire import verify_read, crc16
        self.assertEqual(worker.WIDE_PAIRED_SPANS, frozenset({(584,125)}))
        self.assertEqual(worker.POWER_SNAPSHOT_SPANS, frozenset(scan.POWER_PRIORITY))
        for slave in (1,2):
            request=worker.make_read("rtu_tcp",slave,3,584,125,wide_snapshot=True)
            words=list(range(125))
            body=bytes([slave,3,250])+struct.pack(">"+"H"*125,*words)
            verify_read(transport="gateway",wire_format="rtu",slave=slave,fc=3,
                        address=584,count=125,status="ok",request=request,
                        response=body+crc16(body).to_bytes(2,"little"),words=words,bits=[])
        for transport,fc,address,count,flags in (
            ("rtu_tcp",3,584,125,{}),
            ("rtu_tcp",3,584,125,{"power_snapshot":True}),
            ("rtu_tcp",3,584,125,{"power_snapshot":True,"wide_snapshot":True}),
            ("rtu_tcp",3,587,122,{"wide_snapshot":True}),
            ("rtu_tcp",3,500,43,{"wide_snapshot":True}),
            ("rtu_tcp",3,584,126,{"wide_snapshot":True}),
            ("rtu_tcp",4,584,125,{"wide_snapshot":True}),
            ("rtu_tcp",6,584,125,{"wide_snapshot":True}),
            ("modbus_tcp",3,584,125,{"wide_snapshot":True}),
        ):
            with self.subTest(transport=transport,fc=fc,address=address,count=count,flags=flags):
                with self.assertRaises(ValueError):
                    worker.make_read(transport,1,fc,address,count,**flags)

    def test_wide_poll_requires_explicit_approval_and_persistent_transport(self):
        from standalone import poll_worker as worker
        config=dict(device_key="deye_inverter_1",gateway_ip="192.168.89.106",
                    gateway_port=50006,transport="rtu_tcp",slave_id=1,timeout_ms=2500,
                    function_code=3,register_address=584,register_count=125,wide_snapshot=True)
        for approved,enabled,slave in (("NO",True,1),("YES",False,1),("YES",True,3)):
            with patch.dict(os.environ,{"RAKURS_ALLOWED_GATEWAY_IPS":"192.168.89.106",
                                       "RAKURS_WIDE_PAIRED_APPROVED":approved}), \
                    patch.object(worker.persistent_rtu,"enabled",enabled), \
                    patch.object(worker.socket,"create_connection") as connect:
                with self.assertRaises(PermissionError):
                    worker.poll_probe(dict(config,slave_id=slave))
                connect.assert_not_called()

    def test_counter_allowlist_is_separate_and_exact(self):
        import struct
        from standalone import poll_worker as worker
        from standalone.modbus_wire import verify_read, crc16
        self.assertEqual(worker.COUNTER_SNAPSHOT_SPAN,(500,43))
        self.assertEqual(worker.POWER_SNAPSHOT_SPANS,frozenset(scan.POWER_PRIORITY))
        self.assertEqual(worker.WIDE_PAIRED_SPANS,frozenset({(584,125)}))
        for slave in (1,2):
            req=worker.make_read("rtu_tcp",slave,3,500,43,counter_snapshot=True)
            words=list(range(43))
            raw=bytes([slave,3,86])+struct.pack(">"+"H"*43,*words)
            verify_read(transport="gateway",wire_format="rtu",slave=slave,fc=3,
                        address=500,count=43,status="ok",request=req,
                        response=raw+crc16(raw).to_bytes(2,"little"),words=words,bits=[])
        for transport,fc,a,n,flags in (
            ("rtu_tcp",3,500,43,{}),
            ("rtu_tcp",3,500,43,{"wide_snapshot":True}),
            ("rtu_tcp",3,500,43,{"power_snapshot":True}),
            ("rtu_tcp",3,500,42,{"counter_snapshot":True}),
            ("rtu_tcp",3,514,22,{"counter_snapshot":True}),
            ("rtu_tcp",4,500,43,{"counter_snapshot":True}),
            ("rtu_tcp",6,500,43,{"counter_snapshot":True}),
            ("modbus_tcp",3,500,43,{"counter_snapshot":True}),
            ("rtu_tcp",3,500,43,{"counter_snapshot":True,"wide_snapshot":True}),
        ):
            with self.assertRaises(ValueError):
                worker.make_read(transport,1,fc,a,n,**flags)
        cfg=dict(device_key="deye_inverter_1",gateway_ip="192.168.89.106",
                 gateway_port=50006,transport="rtu_tcp",slave_id=1,timeout_ms=2500,
                 function_code=3,register_address=500,register_count=43,counter_snapshot=True)
        for approval,enabled,slave in (("NO",True,1),("YES",False,1),("YES",True,3)):
            with patch.dict(os.environ,{"RAKURS_ALLOWED_GATEWAY_IPS":"192.168.89.106",
                                       "RAKURS_WIDE_COUNTERS_APPROVED":approval}), \
                    patch.object(worker.persistent_rtu,"enabled",enabled), \
                    patch.object(worker.socket,"create_connection") as connect:
                with self.assertRaises(PermissionError):
                    worker.poll_probe(dict(cfg,slave_id=slave))
                connect.assert_not_called()

    def test_wide_counter_credit_only_after_good_archive(self):
        from collections import deque
        device=dict(id=1,device_key="deye_inverter_1",gateway_ip="192.168.89.106",
                    gateway_port=50006,transport="rtu_tcp",slave_id=1,timeout_ms=2500)
        priorities=[(500,1),(529,7),(536,6),(540,8),(552,7)]
        for opt_in,approval,status,receipt in (
            (True,"YES","ok","saved"),
            (True,"YES","exception","saved"),
            (True,"YES","ok","duplicate"),
            (False,"YES","ok","saved"),
            (True,"NO","ok","saved"),
        ):
            with self.subTest(opt_in=opt_in,approval=approval,status=status,receipt=receipt):
                state=scan.Sweep()
                state.queue.clear()
                def probe(cfg):
                    a,n=cfg["register_address"],cfg["register_count"]
                    wide=(a,n)==(500,43)
                    self.assertEqual(cfg.get("counter_snapshot",False),wide)
                    good=not wide or status=="ok"
                    return dict(device_key=device["device_key"],slave_id=1,
                                quality="good" if good else "partial",
                                frames=[dict(status="ok" if good else status,
                                    function_code=3,start_address=a,requested_count=n)],
                                fields=[],signals=[])
                def persist(db,payload):
                    f=payload["frames"][0]
                    return {"status":receipt if (f["start_address"],f["requested_count"])==(500,43) else "saved"}
                with patch.dict(os.environ,{"RAKURS_FULL_REGISTER_SCAN_APPROVED":"YES",
                        "RAKURS_POLL_COMMISSIONED":"YES","RAKURS_RAW_GROUP_CAPTURE_APPROVED":"YES",
                        "RAKURS_RAW_REGISTER_EVENTS_APPROVED":"NO","RAKURS_WIDE_COUNTERS_APPROVED":approval}), \
                     patch.object(scan.persistent_rtu,"enabled",True), \
                     patch.object(scan.persistent_rtu,"quarantined",return_value=False), \
                     patch.object(scan,"_STATES",{scan.identity(device):state}), \
                     patch.object(state,"priority_cycle",return_value=deque(priorities)), \
                     patch.object(scan,"ready_devices",return_value=[device]), \
                     patch.object(scan,"monotonic",return_value=100.0), \
                     patch.object(scan,"poll_probe",side_effect=probe) as calls, \
                     patch.object(scan,"persist",side_effect=persist):
                    report=scan.capture_supplemental(None,device,deadline=130,permit=lambda:True,
                                                     counter_wide=opt_in)
                actual=[(c.args[0]["register_address"],c.args[0]["register_count"]) for c in calls.call_args_list]
                allowed=opt_in and approval=="YES"
                successful=allowed and status=="ok" and receipt=="saved"
                expected=([(500,43)] if allowed else [])+(priorities[3:] if successful else priorities)
                self.assertEqual(actual,expected)
                self.assertEqual(report["wide_counter_saved"],successful)
                self.assertEqual(report["counter_priority_skipped"],3 if successful else 0)
                if allowed and not successful:
                    self.assertEqual(state.priority_after[(500,43)],400.0)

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
    def test_gen_status_has_first_supplemental_opportunity(self):
        state=scan.Sweep()
        self.assertEqual(state.priority_cycle(100)[0],(552,7))
        # A failed group must respect the existing cooldown and must not
        # prevent other telemetry from progressing during that cooldown.
        state.priority_after[(552,7)]=160
        self.assertNotIn((552,7),state.priority_cycle(159))
        self.assertEqual(state.priority_cycle(160)[0],(552,7))
        self.assertNotIn((552,7),scan.SLOW)

    def test_fair_priority_and_configuration_coverage(self):
        state=scan.Sweep()
        configs=set()
        for cycle in range(20):
            groups=list(state.priority_cycle(cycle*60))
            fast_count=len(scan.FAST)
            self.assertEqual(groups[:fast_count],list(scan.FAST))
            configs.update(groups[fast_count:fast_count+scan.CONFIG_PER_CYCLE])
        self.assertTrue(set(scan.CONFIG_SPANS)<=configs|set(scan.FAST))
        from standalone.commission_v88_bulk import definitions
        spans=scan.FAST+scan.CONFIG_SPANS
        for field in definitions():
            if int(field["field_key"].split("_")[1])<=112:
                self.assertTrue(any(a<=min(field["addresses"]) and max(field["addresses"])<a+n for a,n in spans),field["field_key"])
        self.assertTrue(any(a<=20 and a+n>=22 for a,n in scan.FAST))
        self.assertEqual(scan.FAST,((552,7),(61,4),(545,8),(0,8),(11,8),(19,4),(604,105),(650,10),(587,8)))
        self.assertEqual(scan.FRESHNESS_SPANS,((61,4),(545,8)))
        self.assertEqual(scan.FRESHNESS_RETRY_SECONDS,60)
        self.assertEqual(scan.FRESHNESS_REFRESH_SECONDS,30)
        for span in scan.FRESHNESS_SPANS:
            self.assertEqual(scan.priority_delay(span,"ok","good"),30)
            self.assertEqual(scan.priority_delay(span,"ok","partial"),60)
            self.assertEqual(scan.priority_delay(span,"timeout","bad"),60)
        self.assertEqual(scan.priority_delay((552,7),"ok","good"),0)
        self.assertEqual(scan.priority_delay((552,7),"timeout","bad"),60)
        groups=list(state.priority_cycle(1201))
        self.assertEqual(len(groups),len(set(groups)))
        for span in scan.FRESHNESS_SPANS:
            state.priority_after[span]=1231
        self.assertTrue(set(scan.FRESHNESS_SPANS).isdisjoint(state.priority_cycle(1230)))
        self.assertTrue(set(scan.FRESHNESS_SPANS)<=set(state.priority_cycle(1231)))
        self.assertTrue(set(range(587,595))<=scan.catalog_addresses())
        self.assertIn((586,2),scan.PRIORITY)
        self.assertIn((590,5),scan.PRIORITY)
        state.queue.clear()
        state.result(10000,8,"timeout",None,10)
        self.assertEqual(list(state.queue),[(10000,8,10+scan.EXTENDED_RETRY_SECONDS)])
        self.assertIsNone(state.next(11,extended=True))
        state.queue.append((100,8,0))
        self.assertEqual(state.next(11,extended=False),(100,8))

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

    def test_extended_backoff_is_per_device_and_recovers(self):
        first,second=scan.Sweep(),scan.Sweep()
        for now in (100,160,220):
            first.extended_result(False,now)
        self.assertEqual(first.extended_failures,3)
        self.assertEqual(first.extended_after,1120)
        self.assertEqual(second.extended_after,0)
        first.extended_result(False,1120)
        self.assertEqual(first.extended_after,2020)
        first.extended_result(True,2020)
        self.assertEqual(first.extended_failures,0)
        self.assertEqual(first.extended_after,2080)

    def test_main_sweep_quota_precedes_optional_probe(self):
        from collections import deque
        device=dict(id=1,device_key="deye_inverter_1",gateway_ip="192.168.89.106",
                    gateway_port=50006,transport="rtu_tcp",slave_id=1,timeout_ms=2500)
        state=scan.Sweep()
        state.queue=deque([(300+i,1,0) for i in range(10)]+[(10000,1,0)])
        priorities=deque((100+i,1) for i in range(15))
        def probe(cfg):
            a,n=cfg["register_address"],cfg["register_count"]
            return dict(device_key=device["device_key"],slave_id=1,
                        quality="partial" if a>=10000 else "good",
                        frames=[dict(status="timeout" if a>=10000 else "ok",
                                     function_code=3,start_address=a,requested_count=n)],
                        fields=[],signals=[])
        with patch.dict(os.environ,{"RAKURS_FULL_REGISTER_SCAN_APPROVED":"YES",
                "RAKURS_POLL_COMMISSIONED":"YES","RAKURS_RAW_GROUP_CAPTURE_APPROVED":"YES",
                "RAKURS_RAW_REGISTER_EVENTS_APPROVED":"NO"}), \
             patch.object(scan,"_STATES",{scan.identity(device):state}), \
             patch.object(state,"priority_cycle",return_value=priorities), \
             patch.object(scan,"ready_devices",return_value=[device]), \
             patch.object(scan,"monotonic",return_value=100.0), \
             patch.object(scan,"poll_probe",side_effect=probe) as calls, \
             patch.object(scan,"persist",return_value={"status":"saved"}), \
             patch.object(scan,"MAX_REQUESTS",16):
            report=scan.capture_supplemental(None,device,deadline=130,permit=lambda:True)
        addresses=[c.args[0]["register_address"] for c in calls.call_args_list]
        self.assertEqual(addresses[:7],list(range(100,107)))
        # The ordinary sweep gets exactly its quota before the optional
        # probe, and nothing refills the cycle after the quota is spent.
        self.assertEqual([a for a in addresses[:addresses.index(10000)] if 300<=a<310],
                         list(range(300,300+scan.MAIN_SWEEP_QUOTA)))
        self.assertEqual([a for a in addresses if 300<=a<310],
                         list(range(300,300+scan.MAIN_SWEEP_QUOTA)))
        self.assertEqual(report["extended_groups"],1)
        self.assertEqual(report["extended_consecutive_failures"],1)
        self.assertEqual(report["attempted_groups"],16)

if __name__=="__main__":
    unittest.main()
