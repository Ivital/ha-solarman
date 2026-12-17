"""Shared voltage windows, gaps and independent offline wire comparison."""
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import archive_integrity as ai
from manual_rakurs_v166_grid_frames import wire


def row(i=0, **kw):
    r = dict(observed_at_utc=datetime(2026,12,12)+timedelta(seconds=i),frame_id=i+1,
             l1=230,l2=230,l3=230,hz=50,load_w=1456,battery_w=-321)
    return {**r,**kw}


class GridFrames(unittest.TestCase):
    def test_zero_and_rejection_have_different_meaning(self):
        r = ai.grid_records([row(0,l1=0,l2=0,l3=0,hz=0),row(1,frame_id=None),
                             row(2,l1=None),row(3,l1=0),row(4,hz=0),row(5),row(6,hz=1000)])
        self.assertEqual(r["voltage_counts"],dict(all_low=1,unknown=3,partial_low=1,
                                                   outside_window=1,normal_window=1))
        self.assertEqual(r["zero_triplets"],1)
        self.assertEqual(r["rejected"],1)
        self.assertEqual(r["records"][0]["v0"],0)
        self.assertEqual(r["records"][0]["v5"],D("-0.321"))
        self.assertTrue(all(r["records"][1]["v"+str(i)] is None for i in range(6)))
        self.assertIsNone(r["records"][2]["v0"])
        self.assertIsNone(r["records"][6]["v3"])
        self.assertRaises(ValueError,ai.grid_records,[row(),row()])

    def test_live_same_frame_or_unknown(self):
        def reading(i,n):
            return dict(field_key=f"p3_{i:04d}",unit="Hz" if i==169 else "V",frame_id=5,
                        observed_at_utc=datetime(2026,12,12),value=n)
        d = dict(grid_voltage=[reading(i,230) for i in (162,163,164)],grid_frequency=reading(169,50))
        self.assertEqual(ai.grid_observation(d)["state"],"normal_window")
        d["grid_frequency"]["value"] = 40
        self.assertEqual(ai.grid_observation(d)["state"],"outside_window")
        d["grid_frequency"]["frame_id"] = 6
        self.assertEqual(ai.grid_observation(d),{"state":"unknown"})
        d["grid_frequency"] = None
        self.assertEqual(ai.grid_observation(d),{"state":"unknown"})

    def test_four_wire_values_across_two_slots(self):
        data=[]
        for slot in [1,2]:
            buf=bytearray(255 if slot==1 else 259)
            start=3 if slot==1 else 9
            struct.pack_into(">HHH",buf,start+28,2300,2101,2212)
            struct.pack_into(">H",buf,start+50,4997)
            data.append(dict(slot=slot,poll_uid="valid",frame_id=str(slot),response_hex=buf.hex(),
                             voltage_state="normal_window"))
        reference=wire(data)
        for slot in [1,2]:
            r=ai.grid_records([row(frame_id=slot,l2=D("210.1"),l3=D("221.2"),hz=D("49.97"))])
            self.assertEqual(reference[slot],(r["voltage_digest"],r["voltage_counts"]))

    def test_grid_chunks_fall_back_without_truncating(self):
        lo=datetime(2026,12,16)
        hi=lo+timedelta(hours=4)
        calls=[]
        def query(sql,args):
            start,end=args[-4:-2]
            calls.append((start,end))
            if end-start>timedelta(hours=2):
                return [None]*(ai.CHANNEL_ROWS+1)
            return []
        self.assertEqual(ai.day_frames(query,1,{},lo,hi,fields=ai.GRID_DAY_FIELDS),{})
        self.assertEqual(calls,[(lo,hi),(lo,lo+timedelta(hours=2)),
                                (lo+timedelta(hours=2),hi)])

    def test_dense_two_hour_chunk_is_not_truncated(self):
        lo=datetime(2026,12,16)
        calls=[]
        def query(sql,args):
            calls.append(args[-4:-2])
            return [None]*(ai.CHANNEL_ROWS+1)
        with self.assertRaisesRegex(ValueError,"Daily frames overflow"):
            ai.day_frames(query,1,{},lo,lo+timedelta(hours=4),fields=ai.GRID_DAY_FIELDS)
        self.assertEqual(len(calls),2)

    def test_battery_chunk_size_unchanged(self):
        lo=datetime(2026,12,16)
        calls=[]
        def query(sql,args):
            calls.append(args[-4:-2])
            return []
        ai.day_frames(query,1,{},lo,lo+timedelta(hours=4))
        self.assertEqual(calls,[(lo,lo+timedelta(hours=3)),
                                (lo+timedelta(hours=3),lo+timedelta(hours=4))])
