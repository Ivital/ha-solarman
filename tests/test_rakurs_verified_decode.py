"""Decoder core tests: real-frame admission and explicit transforms."""
import sys
import unittest
from pathlib import Path
from decimal import Decimal
from unittest.mock import MagicMock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy"/"rakurs"))
from standalone.verified_decode import decode_words,decode_binding,rule_revision,write_decoded,DecodeError

class VerifiedDecoderTests(unittest.TestCase):
    def test_signed_and_word_order(self):
        self.assertEqual(decode_words([0xFFFF],{"mode":"numeric","signed":True,"scale":".1"}),(Decimal("-.1"),None,"good"))
        self.assertEqual(decode_words([2,1],{"mode":"numeric","signed":False,"scale":"1","word_order":[1,0]})[0],Decimal(65538))
        self.assertEqual(decode_words([65535],{"mode":"numeric","signed":False,"scale":"1","invalid_words":[[65535]]})[2],"sentinel")
    def test_input_component_sum(self):
        rule=dict(mode="sum_words",signed=False,scale="1",invalid_components=[65535],maximum="40000")
        self.assertEqual(decode_words([100,200,300,400],rule)[0],Decimal(1000))
        self.assertEqual(decode_words([0,65535,0,0],rule)[2],"sentinel")
        self.assertEqual(decode_words([20000,21000,0,0],rule)[2],"out_of_range")
        self.assertEqual(decode_words([65516,10],dict(mode="sum_words",signed=True,scale=".01"))[0],Decimal("-.10"))
        from standalone.commission_power_fields import input_definitions
        profile=input_definitions()
        self.assertEqual(len(profile),3)
        self.assertEqual([f["signal_key"] for f in profile],["pv_power",None,None])

    def test_guarded_bms_current(self):
        rule={"mode":"deye_bms_current"}
        for current in (49,58,70):
            self.assertEqual(decode_words([82,5270,current],rule),
                             (Decimal(current),None,"good"))
        for words in ([0,0,0],[82,0,70],[101,5270,70],[82,65535,70]):
            self.assertEqual(decode_words(words,rule),(None,None,"invalid_bms_context"))
        for raw,current in ((65482,-54),(65487,-49),(65484,-52),(65533,-3),(65532,-4),(65534,-2)):
            self.assertEqual(decode_words([99,5610,raw],rule),
                             (Decimal(current),None,"good"))
        for current in (0,65535):
            self.assertEqual(decode_words([82,5270,current],rule),
                             (None,None,"unverified_current_regime"))
        for current in (1001,64535,32768):
            self.assertEqual(decode_words([82,5270,current],rule),(None,None,"out_of_range"))
        with self.assertRaises(DecodeError):
            decode_words([70],rule)
        with self.assertRaises(DecodeError):
            decode_words([82,5270,70],dict(rule,word_order=[2,1,0]))
        identity={str(i):i for i in (3,4,5,6,7,11)}
        binding=dict(device_id=1,serial_number="TEST",function_code=3,start_address=214,
                     word_count=3,rule_json=rule,identity_words_json=identity,
                     mapping_revision=rule_revision(rule,identity,"TEST",3,214,3))
        frame=dict(device_id=1,serial_number="TEST",status="ok",quality="good",
                   ingest_source="rakurs_full_scan",function_code=3,start_address=210,
                   words=[5840,0,164,566,82,5270,70,1180])
        result=decode_binding(binding,frame,identity)
        self.assertEqual(result["value_decimal"],Decimal(70))
        self.assertEqual(result["words"],[82,5270,70])
        self.assertIsNone(decode_binding(binding,dict(frame,words=frame["words"][:6]),identity))
        self.assertIsNone(decode_binding(binding,dict(frame,device_id=2),identity))

    def test_v126_guarded_bms_temperature_and_switch_status(self):
        rule={"mode":"deye_bms_temperature","word_offsets":[0,1,3]}
        for words,expected in (([71,5330,1210],Decimal("21")),

                               ([0,5300,1000],Decimal("0")),
                               ([100,5800,800],Decimal("-20"))):
            self.assertEqual(decode_words(words,rule),(expected,None,"good"))
        for words in ([0,0,0],[101,5330,1210],[71,65535,1210]):
            self.assertEqual(decode_words(words,rule)[2],"invalid_bms_context")
        for words in ([71,5330,0],[71,5330,65535]):
            self.assertEqual(decode_words(words,rule)[2],"out_of_range")
        identity={str(i):i for i in (3,4,5,6,7,11)}
        binding=dict(device_id=1,serial_number="TEST",function_code=3,start_address=214,
                     word_count=3,rule_json=rule,identity_words_json=identity,
                     mapping_revision=rule_revision(rule,identity,"TEST",3,214,3))
        frame=dict(device_id=1,serial_number="TEST",status="ok",quality="good",
                   ingest_source="rakurs_poll_worker",function_code=3,start_address=210,
                   words=[5840,0,370,600,71,5330,65400,1210])
        self.assertEqual(decode_binding(binding,frame,identity)["value_decimal"],Decimal(21))
        self.assertIsNone(decode_binding(binding,dict(frame,words=frame["words"][:-1]),identity))
        self.assertIsNone(decode_binding(binding,dict(frame,device_id=2),identity))
        switch={"mode":"deye_switch_status"}
        self.assertEqual(decode_words([17],switch),(None,"Power on","good"))
        self.assertEqual(decode_words([16],switch),(None,"Power off","good"))
        self.assertEqual(decode_words([65535],switch)[2],"unknown_enum")

    def test_v126_generator_hours_profile(self):
        from standalone.commission_v126_document_fields import FIELDS,NEW_METADATA,EXPECTED_NEW_BINDINGS
        fields={f[0]:f for f in FIELDS}
        self.assertEqual(EXPECTED_NEW_BINDINGS,sum(len(f[5]) for f in FIELDS))
        self.assertEqual(EXPECTED_NEW_BINDINGS,9)
        self.assertEqual(len(NEW_METADATA),3)
        self.assertEqual(fields["v1053_0217"][5],(1,))
        total=fields["v1053_0512"]
        daily=fields["v1053_0539"]
        self.assertEqual(total[3],[512,513])
        self.assertEqual(daily[3],[539])
        self.assertEqual(total[5],(1,2))
        self.assertEqual(daily[5],(1,2))
        self.assertEqual(decode_words([5,0],total[4]),(Decimal("0.5"),None,"good"))
        self.assertEqual(decode_words([51618,0],total[4]),(Decimal("5161.8"),None,"good"))
        self.assertEqual(decode_words([0,1],total[4]),(Decimal("6553.6"),None,"good"))
        self.assertEqual(decode_words([65535,65535],total[4])[2],"sentinel")
        self.assertEqual(decode_words([0],daily[4]),(Decimal("0"),None,"good"))
        self.assertEqual(decode_words([240],daily[4]),(Decimal("24"),None,"good"))
        self.assertEqual(decode_words([241],daily[4])[2],"out_of_range")
        self.assertEqual(decode_words([65535],daily[4])[2],"sentinel")

    def test_deye_clock(self):
        rule={"mode":"deye_clock"}
        self.assertEqual(decode_words([0x1a0c,0x050c,0x030e],rule),
                         (None,"2026-12-05T12:03:14","good"))
        self.assertEqual(decode_words([0x1a0c,0x050c,0x021e],rule),
                         (None,"2026-12-05T12:02:30","good"))
        self.assertEqual(decode_words([0x1802,0x1d17,0x3b3b],rule),
                         (None,"2024-02-29T23:59:59","good"))
        for words in ([0,0,0],[0xffff]*3,[0x1902,0x1d17,0],[0x1a0d,0x050c,0],
                      [0x1a0c,0x0518,0],[0x1a0c,0x050c,0x003c]):
            self.assertEqual(decode_words(words,rule),(None,None,"invalid_datetime"))
        for words in ([0x1a0c],[0x1a0c,0x050c]):
            with self.assertRaises(DecodeError):
                decode_words(words,rule)
        with self.assertRaises(DecodeError):
            decode_words([0x1a0c,0x050c,0x030e],dict(rule,word_order=[2,1,0]))

    def test_text_enum_bits(self):
        self.assertEqual(decode_words([0x4142],{"mode":"ascii","byte_order":"big"}),(None,"AB","good"))
        self.assertEqual(decode_words([3],{"mode":"enum","lookup":{"3":"On"}}),(None,"On","good"))
        self.assertEqual(decode_words([3],{"mode":"enum","lookup":{}})[2],"unknown_enum")
        self.assertIn('"bits":[0,2]',decode_words([5],{"mode":"bitmask","lookup":{"0":"A"}})[1])
        self.assertEqual(decode_words([8],{"mode":"bit","bit":3})[0],Decimal(1))
    def test_binding_identity_and_frame(self):
        rule={"mode":"numeric","signed":False,"scale":"1","minimum":"0","maximum":"100"}
        identity={str(i):i for i in (3,4,5,6,7,11)}
        binding=dict(device_id=1,serial_number="2603200763",function_code=3,start_address=588,word_count=1,
                     rule_json=rule,identity_words_json=identity,
                     mapping_revision=rule_revision(rule,identity,"2603200763",3,588,1))
        frame=dict(device_id=1,serial_number="2603200763",status="ok",quality="good",
                   ingest_source="rakurs_poll_worker",function_code=3,start_address=587,words=[5437,70])
        self.assertEqual(decode_binding(binding,frame,identity)["value_decimal"],Decimal(70))
        self.assertIsNone(decode_binding(binding,dict(frame,device_id=2),identity))
        self.assertIsNone(decode_binding(binding,dict(frame,ingest_source="generated"),identity))
        self.assertIsNone(decode_binding(binding,dict(frame,words=[5437]),identity))
        self.assertIsNone(decode_binding(binding,frame,dict(identity,**{"11":999})))
        with self.assertRaises(DecodeError):decode_binding(dict(binding,mapping_revision="0"*64),frame,identity)
    def test_sparse_power_requires_single_complete_frame(self):
        from standalone.verified_decode import binding_span
        identity={str(i):i for i in (3,4,5,6,7,11)}
        rule=dict(mode="numeric",signed=True,scale="1",word_order=[1,0],word_offsets=[0,89])
        binding=dict(device_id=1,serial_number="2603200763",function_code=3,start_address=619,word_count=2,
                     rule_json=rule,identity_words_json=identity,
                     mapping_revision=rule_revision(rule,identity,"2603200763",3,619,2))
        words=[0]*105
        words[15]=65535
        words[104]=65535
        frame=dict(device_id=1,serial_number="2603200763",status="ok",quality="good",
                   ingest_source="rakurs_full_scan",function_code=3,start_address=604,words=words)
        self.assertEqual(binding_span(binding),90)
        self.assertEqual(decode_binding(binding,frame,identity)["value_decimal"],Decimal(-1))
        self.assertEqual(decode_binding(binding,frame,identity)["words"],[65535,65535])
        self.assertIsNone(decode_binding(binding,dict(frame,words=words[:-1]),identity))
        for offsets in ([0,125],[1,89],[0,0],[89,0],[0,True]):
            with self.assertRaises(DecodeError):
                binding_span(dict(binding,rule_json=dict(rule,word_offsets=offsets)))

    def test_worker_rechecks_wire_and_raw_metadata(self):
        from standalone.decoder_worker import verified_frame
        from standalone.modbus_wire import crc16
        def rtu(body):return body+crc16(body).to_bytes(2,"little")
        cur=MagicMock()
        frame=dict(quality="good",status="ok",function_code=3,ingest_source="rakurs_poll_worker",
                   poll_id=1,frame_id=2,device_id=1,start_address=588,requested_count=1,
                   captured_at_utc="t",transport="gateway",slave_id=1,
                   request_bytes=rtu(bytes.fromhex("0103024c0001")),
                   response_bytes=rtu(bytes.fromhex("0103020046")))
        raw=dict(register_address=588,raw_uint16=70,observed_at_utc="t",
                 function_code=3,quality="good",ingest_source="rakurs_poll_worker")
        cur.fetchall.return_value=[raw]
        self.assertEqual(verified_frame(cur,frame)["words"],[70])
        cur.fetchall.return_value=[dict(raw,raw_uint16=71)]
        with self.assertRaises(ValueError):verified_frame(cur,frame)
        cur.fetchall.return_value=[dict(raw,observed_at_utc="wrong")]
        with self.assertRaises(DecodeError):verified_frame(cur,frame)
    def test_worker_without_bindings_does_not_advance(self):
        from standalone.decoder_worker import step
        db=MagicMock();cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value={"last_poll_id":0}
        cur.fetchall.return_value=[]
        self.assertEqual(step(db),(0,0))
        db.rollback.assert_called_once();db.commit.assert_not_called()
    def test_dashboard_units(self):
        from standalone.verified_decode import dashboard_value
        self.assertEqual(dashboard_value(Decimal("5437"),"W","кВт"),Decimal("5.437"))
        self.assertEqual(dashboard_value(Decimal("229.4"),"V","В"),Decimal("229.4"))
        self.assertEqual(dashboard_value(Decimal("50"),"Hz","Гц"),Decimal("50"))
        with self.assertRaises(DecodeError):dashboard_value(Decimal(1),"A","V")
    def test_evidence_and_unit(self):
        binding=dict(device_id=1,field_id=1,signal_id=1,field_unit="%",signal_unit="%")
        frame=dict(captured_at_utc="2026-12-04",poll_id=7,frame_id=8)
        result=dict(state="good",value_decimal=Decimal(70),value_text=None,words=[70],mapping_revision="a"*64)
        db=MagicMock();cur=db.cursor.return_value.__enter__.return_value;cur.fetchone.return_value=None
        self.assertTrue(write_decoded(db,binding,frame,result))
        sql=" ".join(call.args[0] for call in cur.execute.call_args_list)
        self.assertIn("INSERT INTO rakurs_modbus_field_samples",sql)
        self.assertIn("INSERT INTO rakurs_samples",sql)
        self.assertIn("INSERT INTO rakurs_decoded_evidence",sql)
        cur.reset_mock()
        with self.assertRaises(DecodeError):write_decoded(db,dict(binding,signal_unit="V"),frame,result)
        cur.execute.assert_not_called()
        self.assertFalse(write_decoded(db,binding,frame,dict(result,state="sentinel")))

    def test_load_sum_and_losses_modes(self):
        load_rule={"mode":"deye_sum_s32_pairs","scale":"1","minimum":"-120000",
                   "maximum":"120000","word_offsets":[0,17,75,89]}
        self.assertEqual(decode_words([616,65529,65535,0],load_rule),(Decimal("609"),None,"good"))
        self.assertEqual(decode_words([63536,3500,0,65535],load_rule),(Decimal("1500"),None,"good"))
        self.assertEqual(decode_words([0,0,10,0],load_rule)[2],"out_of_range")
        pl_rule={"mode":"deye_power_losses","scale":"1","minimum":"-40000",
                 "maximum":"40000","invalid_components":[65535],
                 "word_offsets":[0,46,82,83,84,85,104]}
        self.assertEqual(decode_words([690,1148,584,0,0,0,0],pl_rule),(Decimal("126"),None,"good"))
        self.assertEqual(decode_words([88,65529,0,0,0,0,65535],pl_rule),(Decimal("95"),None,"good"))
        self.assertEqual(decode_words([64536,400,1500,0,0,0,0],pl_rule),(Decimal("100"),None,"good"))
        self.assertEqual(decode_words([88,0,65535,0,0,0,0],pl_rule)[2],"sentinel")
        dl_rule={"mode":"deye_daily_losses","scale":"0.1","minimum":"-500",
                 "maximum":"500","invalid_components":[65535],
                 "word_offsets":[0,1,6,7,12,15,22]}
        self.assertEqual(decode_words([65,67,252,0,252,16,0],dl_rule),(Decimal("1.8"),None,"good"))
        self.assertEqual(decode_words([64,61,254,0,258,33,0],dl_rule),(Decimal("2.6"),None,"good"))
        self.assertEqual(decode_words([65,67,65535,0,252,16,0],dl_rule)[2],"sentinel")
        identity={str(i):i for i in (3,4,5,6,7,11)}
        b_load=dict(device_id=1,serial_number="TEST",function_code=3,start_address=616,
                    word_count=4,rule_json=load_rule,identity_words_json=identity,
                    mapping_revision=rule_revision(load_rule,identity,"TEST",3,616,4))
        words=[0]*125
        words[616-584]=616; words[705-584]=0
        words[633-584]=65529; words[691-584]=65535
        frame=dict(device_id=1,serial_number="TEST",status="ok",quality="good",
                   ingest_source="rakurs_poll_worker",function_code=3,start_address=584,words=words)
        self.assertEqual(decode_binding(b_load,frame,identity)["value_decimal"],Decimal("609"))
        sys.path.insert(0,str(ROOT/"deploy"/"rakurs"/"standalone"/"ops"))
        from commission_load_losses import FIELDS,EXPECTED_NEW_BINDINGS
        self.assertEqual(EXPECTED_NEW_BINDINGS,sum(len(f[5]) for f in FIELDS))
        self.assertEqual(EXPECTED_NEW_BINDINGS,12)

if __name__=="__main__":unittest.main()
