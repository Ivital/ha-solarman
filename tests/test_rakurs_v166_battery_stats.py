from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import MagicMock, Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import archive_integrity as ai
from standalone.verified_decode import rule_revision
from manual_rakurs_v166_battery_stats import from_wire, verify
from test_rakurs_v100_wide_snapshot import fixture

T = datetime(2026,12,11,22)


def frame(t,w=0,a=0,f=1):
    return dict(observed_at_utc=T+timedelta(seconds=t),frame_id=f,watts=D(w),amps=D(a))


def bms(t,limit=0):
    return dict(observed_at_utc=T+timedelta(seconds=t),frame_id=3,volts=D("53.2"),
                charge=limit,discharge=100)


class BatteryStats(unittest.TestCase):
    def test_signed_net_over_pairs_and_real_zero(self):
        a = {"a":frame(0,120,2),"b":frame(10,-50,-1)}
        b = {"a":frame(2,-120,-2),"b":frame(11,-100,-3)}
        r = ai.battery_statistics(a,b,{"a":bms(5),"b":bms(15.000001)})
        self.assertEqual(r["stats"]["net_w"],dict(n=2,zeros=1,low=-150,mean=-75,high=0))
        self.assertEqual(r["stats"]["net_a"]["mean"],-2)
        self.assertEqual(r["opposing"],1)
        self.assertEqual(r["bms_missing"],{"timing":1})
        self.assertEqual(r["stats"]["charge_w"]["zeros"],1)
        self.assertEqual(r["stats"]["discharge_w"]["low"],5320)
        self.assertFalse(r["physical_verified"])
        self.assertEqual(r["peak"]["batch_id"],"b")

    def test_missing_never_zero(self):
        a = {i:frame(1) for i in range(6)}
        b = {0:frame(0),1:frame(3.000001),2:frame(2,f=None),3:frame(2),4:frame(2,a=1001)}
        a[3]["amps"] = None
        r = ai.battery_statistics(a,b,{})
        self.assertEqual(r["state"],"no_pairs")
        self.assertEqual(r["excluded"],dict(unpaired=1,rejected_frame=1,timing=2,missing_or_invalid_value=2))
        self.assertIsNone(r["stats"]["net_w"]["mean"])
        self.assertEqual(r["stats"]["net_a"]["zeros"],0)
        self.assertEqual(ai.battery_statistics({}, {}, {})["state"],"empty")
        for c in ({},{1:bms(0)},{1:bms(2,None)},{1:bms(2,-1)},{1:bms(2,1001)}):
            result = ai.battery_statistics({1:frame(0)},{1:frame(1)},c)
            self.assertEqual((result["pairs"],result["bms_frames"]),(1,0))
            self.assertIsNone(result["stats"]["charge_w"]["low"])

    def test_binding_revision_and_sparse_offsets(self):
        device = fixture(True)[0][0]
        for offsets in ([0,3],[0,1]):
            rule = dict(mode="sum_words",word_offsets=offsets,scale=".01",signed=True)
            b = dict(field_key="p3_0160",unit="A",start_address=591,word_count=2,
                     rule_json=rule,identity_words_json=[123],
                     mapping_revision=rule_revision(rule,[123],device["serial_number"],3,591,2))
            def read():
                return ai.battery_bindings(Mock(return_value=[b]),device,ai.BRANCH_FIELDS)
            if offsets==[0,3]:
                self.assertIn("p3_0160",read())
            else:
                self.assertRaises(ValueError,read)
            b["mapping_revision"]="0"*64
            self.assertRaises(ValueError,read)

    def test_bounded_day_and_duplicate(self):
        db = MagicMock()
        cur = db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = {"utc":T+timedelta(days=2)}
        cur.fetchall.return_value = []
        result = ai.channel_day(db,fixture(True)[0],datetime(2026,12,12).date(),battery=True)
        self.assertEqual(result["start"],T)
        self.assertTrue(result["complete_day"])
        self.assertEqual(cur.fetchall.call_count,3*9)
        db.rollback.assert_called_once()
        row = dict(poll_uid="v100p_"+"9"*32+"_01",observed_at_utc=T)
        for rows in ([row,row],[None]*4097,[dict(row,poll_uid="v100p_"+"9"*32+"_02")]):
            self.assertRaises(ValueError,ai.battery_frames,Mock(return_value=rows),1,{},T,T+timedelta(hours=1))

    def test_independent_wire_reference(self):
        key = "v100p_"+"9"*32
        rows = []
        for slot in (1,2):
            buf = bytearray(255 if slot==1 else 259)
            struct.pack_into(">hhxx xxh",buf,12+(3 if slot==1 else 9),-123,100,-222)
            rows.append(dict(slot=slot,frame_id=slot,poll_uid=key+f"_0{slot}",response_hex=buf.hex(),
                             captured_utc=(T+timedelta(seconds=slot)).isoformat()+"Z"))
        valid = from_wire(rows)
        d = ai.battery_statistics({key:frame(1,-123,"-1.22")},{key:frame(2,-123,"-1.22",2)},{})
        verify(d,valid)
        d["stats"]["net_a"]["low"]=0
        self.assertRaises(ValueError,verify,d,valid)
