import json
import struct
import sys
import unittest
from datetime import datetime,timedelta
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]/"deploy/rakurs"
sys.path.insert(0,str(ROOT))
from standalone import archive_integrity as ai
from standalone.modbus_wire import crc16


def rtu(buf):
    return buf+crc16(buf).to_bytes(2,"little")


def frame(start=10040,values=(0,)):
    n=len(values)
    return dict(start_address=start,requested_count=n,device_id=1,slave_id=1,function_code=3,
                ingest_source="rakurs_full_scan",transport="gateway",poll_id=42,fingerprint_poll_id=42,
                request_count=1,sequence_no=1,frame_status="ok",status="complete",quality="good",
                frame_id=8,captured_at_utc=datetime(2026,12,12),response_count=1,exception_count=0,
                request_bytes=rtu(struct.pack(">BBHH",1,3,start,n)),exception_code=None,
                response_bytes=rtu(bytes([1,3,n*2])+struct.pack(">"+"H"*n,*values)),
                retained=str(n)+":"+"".join(f"{start+i:04X}{v:04X}" for i,v in enumerate(values)))


class Registers(unittest.TestCase):
    def test_reference(self):
        data=json.loads((ROOT/"modbus_full_catalog.json").read_text())["field_definitions"]
        fields=[dict(field_key=f["key"],group_name=f["group"],registers_json=f["registers"],
                     derived=f["derived"]) for f in data]
        inv=ai.address_inventory(fields)
        self.assertEqual((len(fields),inv["catalog_shared"],inv["active_shared"]),(624,90,0))
        self.assertEqual(set(inv["empty_fields"]),{"p3_0130","p3_0131","p3_0157","p3_0158","p3_0159"})
        self.assertEqual((inv["module_groups"],inv["module_words"]),(20,540))
        self.assertEqual(next(i["keys"] for i in inv["overlaps"] if i["address"]==129),["p3_0030","p3_0047"])
        report=ai.extended_summary(fields,[],1)
        self.assertEqual(sum(m["fields"] for m in report["modules"]),380)
        self.assertFalse(report["protocol_support_verified"])
        self.assertEqual(report["state"],"empty")

    def test_sparse_and_states(self):
        a=dict(binding_active=1,binding_start=500,binding_count=1,binding_fc=3,field_key="p3_0146",
               registers_json="[500]",physical_verified=1,observed_at_utc="t",evidence_frame_id=7,
               coverage_state="archived",value_decimal=0)
        b=dict(a,field_key="sparse",binding_start=498,binding_count=2,binding_offsets="[0,2]")
        c=dict(a,field_key="other",binding_fc=4)
        bad=dict(b,field_key="bad",binding_offsets="[2,0]",registers_json="null")
        inv=ai.address_inventory([a,b,c,bad])
        self.assertEqual(inv["active_overlaps"],[dict(fc=3,address=500,keys=["p3_0146","sparse"])])
        self.assertEqual(inv["bound_fc_words"],3)
        self.assertEqual(inv["invalid_fields"],["bad"])
        self.assertEqual(inv["unresolved_active"],["bad"])
        self.assertEqual(inv["device_state"]["reference"],"Standby")
        status=ai.address_inventory([dict(a,value_decimal=5)])["device_state"]
        self.assertEqual(status["code"],5)
        self.assertIsNone(status["reference"])
        self.assertIsNone(ai.address_inventory([dict(a,physical_verified=0)])["device_state"]["code"])

    def test_adu_and_identity(self):
        f=frame()
        self.assertEqual(ai.extended_outcome(f,1),"ok")
        self.assertEqual(ai.extended_outcome(frame(values=tuple(range(125))),1),"ok")
        for change in [dict(response_bytes=f["response_bytes"][:-1]+b"?"),dict(retained="1:27380003"),
                       dict(request_bytes=None),dict(fingerprint_poll_id=None),dict(device_id=2),
                       dict(slave_id=2),dict(sequence_no=2),dict(requested_count=2)]:
            self.assertEqual(ai.extended_outcome(dict(f,**change),1),"unverified")
        fail=dict(f,frame_status="timeout",response_bytes=None,retained=None,exception_count=1,
                  status="partial",response_count=0,error_code="TCP_RECEIVE_TIMEOUT")
        self.assertEqual(ai.extended_outcome(fail,1),"TCP_RECEIVE_TIMEOUT")
        exc=dict(fail,frame_status="exception",response_bytes=rtu(bytes([1,131,2])),exception_code=2,error_code=None)
        self.assertEqual(ai.extended_outcome(exc,1),"exception_2")
        self.assertEqual(ai.extended_outcome(dict(exc,exception_code=3),1),"unverified")
        result=ai.extended_summary([], [f,fail,exc,dict(f,retained=None)],1)
        self.assertEqual(result["outcomes"],dict(ok=1,TCP_RECEIVE_TIMEOUT=1,exception_2=1,unverified=1))
        self.assertEqual(sum(result["ranges"][0]["outcomes"].values()),3)

    def test_dont_splice(self):
        fields=[dict(group_name="Battery 1",field_key="x",registers_json=[10040,10041])]
        m=ai.extended_summary(fields,[frame(),frame(10041)],1)["modules"][0]
        self.assertEqual(m["answered"],2)
        self.assertEqual(m["complete_field_keys"],[])
        m=ai.extended_summary(fields,[frame(values=(0,12))],1)["modules"][0]
        self.assertEqual(m["complete_field_keys"],["x"])

    def test_boundaries(self):
        t=datetime(2026,12,12)
        calls=[]
        ai.extended_day(lambda sql,params:calls.append(params) or [],1,t,t+timedelta(hours=25))
        self.assertEqual(len(calls),10)
        self.assertEqual(calls[-1],(1,t+timedelta(hours=24),t+timedelta(hours=25)))
        with self.assertRaises(ValueError):
            ai.extended_day(lambda sql,args:[{}]*1025 if sql==ai.EXTENDED_SQL else [],1,t,t+timedelta(hours=1))
