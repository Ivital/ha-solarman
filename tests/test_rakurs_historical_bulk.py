"""Bulk replay tests: selection semantics, bounded grouping and atomic write."""
import sys
import unittest
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import MagicMock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import historical_bulk as bulk

STAMP=datetime(2026,12,8,19,30)
def row(fid,delta,device=1,poll=None):
    return {"frame_id":fid,"poll_id":fid if poll is None else poll,
            "device_id":device,"at":STAMP+timedelta(seconds=delta),
            "observed_at_utc":STAMP+timedelta(seconds=delta)}

class BulkTests(unittest.TestCase):
    def test_groups_bound_and_device(self):
        rows=[row(i,0) for i in range(1,34)]+[row(34,301),row(35,302,2)]
        self.assertEqual([len(g) for g in bulk.groups(rows)],[32,1,1,1])

    def test_timeline_same_timestamp_tie(self):
        cur=MagicMock()
        rows=[row(1,-301),row(2,-300),row(3,0,poll=3),row(4,0,poll=3),
              row(5,0,poll=5),row(6,1)]
        cur.fetchall.return_value=rows
        t=bulk.Timeline(cur,1,STAMP,STAMP,{3})
        self.assertEqual(t.nearest(3,STAMP,True,bulk.STRICT)["frame_id"],5)
        self.assertEqual(t.nearest(3,STAMP,False,bulk.HORIZON)["frame_id"],3)
        self.assertEqual(t.nearest(3,STAMP-timedelta(seconds=1),True,bulk.STRICT)["frame_id"],2)
        self.assertIsNone(t.nearest(3,STAMP+timedelta(seconds=302),True,bulk.STRICT))

    def test_timeline_bounds(self):
        cur=MagicMock()
        cur.fetchall.return_value=[row(1,-300),row(2,600)]
        t=bulk.Timeline(cur,1,STAMP,STAMP,{3})
        self.assertEqual(t.nearest(3,STAMP,True,bulk.STRICT)["frame_id"],1)
        self.assertEqual(t.nearest(3,STAMP,False,bulk.HORIZON)["frame_id"],2)
        self.assertIsNone(t.nearest(3,STAMP+timedelta(microseconds=1),True,bulk.STRICT))
        self.assertIsNone(t.nearest(3,STAMP-timedelta(microseconds=1),False,bulk.HORIZON))

    def test_source_verified_once(self):
        cur=MagicMock()
        r=row(7,-1)
        cur.fetchall.return_value=[r]
        frame={"device_id":1,"slave_id":1,"captured_at_utc":STAMP}
        src={"device_id":1,"slave_id":1,"function_code":3,"poll_id":7,
             "captured_at_utc":r["observed_at_utc"],"start_address":3,"words":[42,43]}
        t=bulk.Timeline(cur,1,STAMP,STAMP,{3,4})
        with patch.object(bulk.worker,"verified_frame",return_value=src) as verify:
            self.assertEqual(t.strict(frame,{3,4}),{"3":42,"4":43})
            verify.assert_called_once()
            with self.assertRaises(ValueError):
                t.source(dict(frame,slave_id=2),3,r)

    def test_overflow_guard(self):
        cur=MagicMock()
        cur.fetchall.return_value=[row(1,0)]*(bulk.MAX_OBSERVATIONS+1)
        with self.assertRaises(ValueError):
            bulk.Timeline(cur,1,STAMP,STAMP,{3})

    def test_conflicting_expected_words(self):
        with self.assertRaises(ValueError):
            bulk.expected_words([{"identity_words_json":{"3":1}},
                                 {"identity_words_json":{"3":2}}])

    def test_no_empty_write(self):
        db=MagicMock()
        self.assertEqual(bulk.apply_frame(db,({},[],[],[],None,"already_present")),(0,0))
        db.begin.assert_not_called()

    def test_atomic_rollback_on_binding_change(self):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value={"last_poll_id":100}
        b={"field_id":4,"enabled":1,"mapping_revision":"a"}
        f={"frame_id":9,"device_id":1,"poll_id":8}
        cur.fetchall.return_value=[dict(b,mapping_revision="b")]
        with patch.object(bulk,"write_decoded_frame") as writer:
            with self.assertRaises(ValueError):
                bulk.apply_frame(db,(f,[b],[(b,{})],[],None,""))
            writer.assert_not_called()
        db.rollback.assert_called_once()
        db.commit.assert_not_called()

if __name__=="__main__":
    unittest.main()
