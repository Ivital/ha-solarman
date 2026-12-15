"""Physical boundary reader tests: synthetic RTU frames, no live I/O."""
import unittest
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import struct
import sys
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import counter_boundary_reader as reader
from standalone.modbus_wire import crc16

START=datetime(2026,12,15,8)
DEVICES=[dict(id=i,slot_no=i,modbus_address=i,kind="inverter",
              member_verified=1,transport_verified=1,serial_number=f"serial{i}",
              device_key=f"device{i}") for i in (1,2)]


def rtu(data):
    return data+crc16(data).to_bytes(2,"little")


def frame(did,hour=0,nonce="a"):
    label=START+timedelta(hours=hour)
    words=[0]*43
    for address in reader.STARTS.values():words[address-500]=100+hour*10
    return dict(poll_id=hour*10+did,poll_uid=f"v200h_{label:%Y%m%d%H}_{nonce*32}_{did:02d}",
                device_id=did,slave_id=did,transport="gateway",poll_status="complete",
                quality="good",ingest_source="rakurs_full_scan",request_count=1,response_count=1,
                exception_count=0,fingerprint=hour*10+did,frame_id=hour*10+did,
                frame_device=did,captured_at_utc=label+timedelta(seconds=did),
                frame_status="ok",function_code=3,start_address=500,requested_count=43,
                request_bytes=rtu(struct.pack(">BBHH",did,3,500,43)),
                response_bytes=rtu(struct.pack(">BBB43H",did,3,86,*words))),words


class ReaderTests(unittest.TestCase):
    def test_redecode_exact_wire_and_reject_mismatch(self):
        f,words=frame(1)
        at=f["captured_at_utc"]
        rows=[dict(register_address=500+i,raw_uint16=w,observed_at_utc=at,function_code=3,
                   quality="good",ingest_source="rakurs_full_scan") for i,w in enumerate(words)]
        evidence=[]
        for key,address in reader.STARTS.items():
            evidence.append(dict(signal_key=key,serial_number="serial1",observed_at_utc=at,
                function_code=3,start_address=address,word_count=2,rule_json={"mode":"numeric",
                "signed":False,"scale":"0.1","word_order":[1,0]},mapping_revision="r",
                evidence_revision="r",identity_variants_json=None,sample_quality="good",
                field_quality="good",sample_source="rakurs_verified_decoder",
                field_source="rakurs_verified_decoder",value_decimal=D(10),field_value=D(10),
                unit="kWh",field_unit="kWh"))
        def query(sql,args):
            return rows if sql==reader.RAW_SQL else evidence
        self.assertEqual(len(reader.qualify_frame(query,f,DEVICES[0])),7)
        evidence[0]["value_decimal"]=D(11)
        with self.assertRaisesRegex(ValueError,"counter_wire_value_mismatch"):
            reader.qualify_frame(query,f,DEVICES[0])
        evidence[0]["value_decimal"]=D(10)
        rows[0]["raw_uint16"]=1
        with self.assertRaises(ValueError):
            reader.qualify_frame(query,f,DEVICES[0])

    def test_missing_or_duplicate_pair_not_used(self):
        frames=[frame(1)[0],frame(2,nonce="b")[0]]
        def query(sql,args):
            self.assertEqual(sql,reader.POLL_SQL)
            return [f for f in frames if f["device_id"]==args[0]]
        result=reader.read_day(query,DEVICES,START,START+timedelta(hours=24),START+timedelta(hours=1))
        self.assertEqual(result["state"],"no_boundary")
        self.assertEqual(len(result["rejected_boundaries"]),1)
        self.assertEqual(len(result["streams"]),14)

    def test_two_qualified_pairs_produce_14_independent_deltas(self):
        frames=[frame(d,h)[0] for h in (0,1) for d in (1,2)]
        revision="a"*64
        def query(sql,args):
            if sql==reader.POLL_SQL:return [f for f in frames if f["device_id"]==args[0]]
            if sql==reader.SITE_COUNTER_BINDING_SQL:return [dict(mapping_revision=revision,identity_variants_json=None)]
            return []
        def qualify(query,f,device):
            value=D(100+10*(f["poll_id"]//10))
            return {key:(value,revision) for key in reader.SITE_COUNTERS}
        with patch.object(reader,"qualify_frame",side_effect=qualify):
            r=reader.read_day(query,DEVICES,START,START+timedelta(hours=24),START+timedelta(hours=2))
        self.assertEqual(len(r["accepted_boundaries"]),2)
        self.assertEqual(len(r["streams"]),14)
        self.assertFalse(r["aggregation_verified"])
        for stream in r["streams"]:
            self.assertEqual(stream["summary"]["observed_delta_kwh"],D(10))
            self.assertIsNone(stream["summary"]["continuity_supported_delta_kwh"])

    def test_same_rule_identity_variants_keep_boundary_continuity(self):
        from standalone.verified_decode import rule_revision
        from standalone import counter_estimates as ce
        frames=[frame(d,h)[0] for h in (0,1) for d in (1,2)]
        def binding(did,key):
            identity={str(a):a for a in (3,4,5,6,7,11,12,14,15,17,18,19,20)}
            candidate={**identity,"15":4486}
            rule={"mode":"numeric","signed":False,"scale":"0.1"}
            args=(f"serial{did}",3,reader.STARTS[key],2)
            base=rule_revision(rule,identity,*args)
            variant=rule_revision(rule,candidate,*args)
            return dict(mapping_revision=base,identity_words_json=identity,rule_json=rule,
                serial_number=args[0],function_code=3,start_address=args[2],word_count=2,
                identity_variants_json=[dict(base_revision=base,identity=candidate,mapping_revision=variant)])
        def query(sql,args):
            if sql==reader.POLL_SQL:
                return [f for f in frames if f["device_id"]==args[0]]
            if sql==reader.SITE_COUNTER_BINDING_SQL:
                return [binding(args[0],args[2])]
            revisions=args[:2]
            did,lo,hi,key,limit=args[2:]
            self.assertEqual(sql,ce.site_counter_rows_sql(revisions))
            return [dict(observed_at_utc=lo+timedelta(minutes=i),value_decimal=D(100)+D(i)/6,
                         unit="kWh",quality="good",archive_evidence_state="recorded",
                         mapping_revision=revisions[int(i>=30)]) for i in range(61)]
        def qualify(query,f,device):
            hour=f["poll_id"]//10
            return {key:(D(100+hour*10),ce.site_counter_binding_revisions([binding(device["id"],key)])[hour])
                    for key in reader.SITE_COUNTERS}
        with patch.object(reader,"qualify_frame",side_effect=qualify):
            result=reader.read_day(query,DEVICES,START,START+timedelta(hours=24),START+timedelta(hours=2))
        for stream in result["streams"]:
            self.assertEqual(stream["summary"]["continuity_supported_delta_kwh"],D(10))

    def test_incomplete_decoder_pair_rejects_both_devices(self):
        frames=[frame(1)[0],frame(2)[0]]
        def query(sql,args):
            return [f for f in frames if f["device_id"]==args[0]]
        def qualify(query,f,device):
            if device["id"]==2:raise ValueError("decoder_pending")
            return {key:(D(10),"r") for key in reader.SITE_COUNTERS}
        with patch.object(reader,"qualify_frame",side_effect=qualify):
            r=reader.read_day(query,DEVICES,START,START+timedelta(hours=24),START+timedelta(hours=1))
        self.assertEqual(r["accepted_boundaries"],[])
        self.assertEqual(r["rejected_boundaries"][0]["reason"],"decoder_pending")


if __name__=="__main__":unittest.main()
