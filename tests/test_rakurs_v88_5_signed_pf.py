"""Signed PF rule migration, strict identity and historical provenance."""
import sys
from pathlib import Path
import unittest
from unittest.mock import patch, MagicMock, mock_open
from datetime import datetime
from decimal import Decimal
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone.commission_v88_5_signed_pf import OLD,NEW,revised,EXPECTED,new_binding,IDENTITY_ADDRESSES
from standalone import commission_v88_5_signed_pf as migration
from standalone.verified_decode import rule_revision,decode_words,decode_binding

def binding(device=1,rule=OLD):
    serial=EXPECTED[device]
    identity={str(a):a for a in (3,4,5,6,7,11)}
    return dict(device_id=device,field_id=180,serial_number=serial,signal_id=None,
                field_unit="%",function_code=3,start_address=621,word_count=1,enabled=1,
                identity_words_json=identity,rule_json=rule,
                mapping_revision=rule_revision(rule,identity,serial,3,621,1))

class SignedPFTests(unittest.TestCase):
    def test_observed_words(self):
        for raw,value in [(65145,"-39.1"),(65268,"-26.8"),(64536,"-100.0"),(1000,"100.0"),(0,"0")]:
            with self.subTest(raw=raw):
                self.assertEqual(decode_words([raw],NEW),(Decimal(value),None,"good"))
        for raw in (1001,64535,32768):
            self.assertEqual(decode_words([raw],NEW)[2],"out_of_range")

    def test_revision_and_identity(self):
        b=binding()
        n=revised(b)
        self.assertNotEqual(n["mapping_revision"],b["mapping_revision"])
        self.assertEqual(b["rule_json"],OLD)
        self.assertEqual(n["identity_words_json"],b["identity_words_json"])
        self.assertEqual(revised(n),n)
        frame=dict(status="ok",quality="good",ingest_source="rakurs_full_scan",
                   serial_number=b["serial_number"],device_id=1,function_code=3,
                   start_address=604,words=[0]*105)
        frame["words"][17]=65145
        result=decode_binding(n,frame,b["identity_words_json"])
        self.assertEqual(result["value_decimal"],Decimal("-39.1"))
        self.assertEqual(result["mapping_revision"],n["mapping_revision"])
        self.assertIsNone(decode_binding(n,frame,{}))
        self.assertEqual(decode_binding(b,frame,b["identity_words_json"])["state"],"out_of_range")

    def test_reject_unexpected_bindings(self):
        for change in (dict(signal_id=1),dict(serial_number="other"),dict(mapping_revision="0"*64),
                       dict(start_address=620),dict(enabled=0),dict(field_unit="W")):
            with self.subTest(change=change),self.assertRaises(ValueError):
                revised(dict(binding(),**change))

def actual_identity(device):
    result={str(a):a for a in IDENTITY_ADDRESSES}
    serial=EXPECTED[device].encode("ascii")
    result.update({str(a):int.from_bytes(serial[(a-3)*2:(a-2)*2],"big") for a in range(3,8)})
    return result

class MigrationIntegrationTests(unittest.TestCase):
    def test_new_binding_requires_complete_serial_evidence(self):
        d=dict(id=1,serial_number=EXPECTED[1])
        identity=actual_identity(1)
        new=new_binding(d,180,identity)
        self.assertEqual(new["rule_json"],NEW)
        self.assertEqual(revised(new),new)
        self.assertIsNone(new_binding(d,180,actual_identity(2)))
        self.assertIsNone(new_binding(d,180,{"3":1}))

    def exercise(self, missing_frame=False):
        # Fake database only; execute the real migration control flow.
        stamp=datetime(2026,12,4,23,55)
        devices=[dict(id=i,serial_number=EXPECTED[i],model="SUN-20K-SG05LP3-EU-SM2",modbus_address=i) for i in (1,2)]
        old=binding(2)
        old["identity_words_json"]=actual_identity(2)
        old["mapping_revision"]=rule_revision(OLD,old["identity_words_json"],old["serial_number"],3,621,1)
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.rowcount=1
        replies=[
            ("one",dict(last_poll_id=100)),
            ("all",devices),
            ("one",dict(id=180,field_name="Grid Power Factor",unit="%")),
            ("all",[old]),
            ("one",dict(n=413)),
            ("one",dict(last=None)),
            ("one",dict(stamp=None)),
            ("all",[] if missing_frame else [dict(device_id=1,poll_id=99,frame_id=99,captured_at_utc=stamp)]),
            ("one",dict(last=98)),
            ("one",dict(stamp=stamp)),
            ("all",[dict(device_id=2,poll_id=98,frame_id=98,captured_at_utc=stamp)]),
            ("one",dict(n=413 if missing_frame else 414))
        ]
        def next_row(kind):
            expected,value=replies.pop(0)
            self.assertEqual(kind,expected)
            return value
        cur.fetchone.side_effect=lambda:next_row("one")
        cur.fetchall.side_effect=lambda:next_row("all")
        def frame(_cur,raw):
            return dict(raw,status="ok",quality="good",ingest_source="rakurs_full_scan",
                        serial_number=EXPECTED[raw["device_id"]],function_code=3,
                        start_address=621,words=[65145 if raw["device_id"]==1 else 1000])
        with patch("standalone.commission_production_pair.connect",return_value=db), \
             patch("builtins.open",mock_open(read_data="APPROVE-SIGNED-PF\n")), \
             patch.object(sys,"argv",["migration","--apply"]), \
             patch.object(migration,"verified_frame",side_effect=frame), \
             patch.object(migration,"identity_for",side_effect=lambda c,f,a:actual_identity(f["device_id"])), \
             patch.object(migration,"write_decoded",return_value=True) as write:
            if missing_frame:
                with self.assertRaisesRegex(ValueError,"PF pair incomplete"):migration.main()
                db.rollback.assert_called_once()
                db.commit.assert_not_called()
                write.assert_not_called()
            else:
                migration.main()
                db.commit.assert_called_once()
                db.rollback.assert_not_called()
                self.assertEqual(write.call_count,1)
                self.assertEqual(write.call_args.args[1]["device_id"],1)
                self.assertEqual(write.call_args.args[3]["value_decimal"],Decimal("-39.1"))
        self.assertEqual(replies,[])
        queries=[c.args[0] for c in cur.execute.call_args_list]
        self.assertEqual(sum(q.startswith("INSERT INTO rakurs_decoder_bindings") for q in queries),0 if missing_frame else 1)
        self.assertEqual(sum(q.startswith("UPDATE rakurs_decoder_bindings") for q in queries),1)
        self.assertFalse(any(q.startswith(("DELETE","UPDATE rakurs_modbus_field_samples","UPDATE rakurs_decoder_progress")) for q in queries))

    def test_missing_binding_and_caught_up_existing_binding(self):
        self.exercise()

    def test_incomplete_pair_rolls_back(self):
        self.exercise(missing_frame=True)

if __name__=="__main__":unittest.main()
