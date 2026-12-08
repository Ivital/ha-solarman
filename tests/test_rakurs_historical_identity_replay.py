"""Retrospective policy unit tests; never access a real database."""
import sys
import unittest
from datetime import datetime,timedelta
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import historical_identity_replay as h

STAMP=datetime(2026,12,8,19,30)
FRAME=dict(frame_id=20,poll_id=20,device_id=1,slave_id=1,serial_number="test",
           transport="gateway",captured_at_utc=STAMP,function_code=3)
EXPECTED={a:a for a in h.IDENTITY_ADDRESSES}


def fixture(before=540,after=50):
    cache={}
    proof=[]
    for a in sorted(EXPECTED):
        sides={}
        for side,fid,pid,delta in (("before",a,10,-before),("after",a+100,30,after)):
            cache[fid]=dict(FRAME,frame_id=fid,poll_id=pid,
                            captured_at_utc=STAMP+timedelta(seconds=delta),
                            start_address=a,words=[a])
            sides[side]={"frame_id":fid,"matches":True}
        proof.append(dict(address=a,**sides))
    return proof,cache


class HistoricalIdentityTests(unittest.TestCase):
    def test_valid_bracket(self):
        proof,cache=fixture()
        identity,record=h.accepted_identity(FRAME,EXPECTED,proof,cache)
        self.assertEqual(identity,{str(a):a for a in EXPECTED})
        self.assertEqual(record["span_seconds"],590)
        self.assertEqual(record["policy"],h.POLICY)
        self.assertEqual(len(record["sources"]),13)

    def test_total_span_not_separate_age(self):
        proof,cache=fixture(400,201)
        self.assertIsNone(h.accepted_identity(FRAME,EXPECTED,proof,cache))

    def test_source_word_not_diagnostic_flag(self):
        proof,cache=fixture()
        cache[3]["words"]=[999]
        self.assertIsNone(h.accepted_identity(FRAME,EXPECTED,proof,cache))

    def test_wrong_identity_and_order(self):
        proof,cache=fixture()
        cache[3]["slave_id"]=2
        self.assertIsNone(h.accepted_identity(FRAME,EXPECTED,proof,cache))
        proof,cache=fixture()
        cache[3]["poll_id"]=21
        self.assertIsNone(h.accepted_identity(FRAME,EXPECTED,proof,cache))

    def test_missing_and_duplicate_addresses(self):
        proof,cache=fixture()
        self.assertIsNone(h.accepted_identity(FRAME,EXPECTED,proof[:-1],cache))
        self.assertIsNone(h.accepted_identity(FRAME,EXPECTED,proof[:-1]+[proof[0]],cache))
        proof[0]["after"]=None
        self.assertIsNone(h.accepted_identity(FRAME,EXPECTED,proof,cache))

    def test_global_bracket_bound(self):
        proof,cache=fixture(500,50)
        cache[103]["captured_at_utc"]=STAMP+timedelta(seconds=101)
        self.assertIsNone(h.accepted_identity(FRAME,EXPECTED,proof,cache))

    def test_transport_and_timestamp(self):
        proof,cache=fixture()
        cache[3]["transport"]="modbus-tcp"
        self.assertIsNone(h.accepted_identity(FRAME,EXPECTED,proof,cache))
        proof,cache=fixture()
        cache[3]["captured_at_utc"]=STAMP
        self.assertIsNone(h.accepted_identity(FRAME,EXPECTED,proof,cache))


if __name__=="__main__":
    unittest.main()
