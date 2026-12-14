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

    def test_strict_only_never_uses_later_identity(self):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value={"last_poll_id":100}
        frame={"frame_id":9,"poll_id":8,"device_id":1,"slave_id":1,
               "captured_at_utc":STAMP,"transport":"gateway"}
        binding={"field_id":4,"identity_words_json":{"18":49248}}
        cur.fetchall.side_effect=[[frame],[binding]]
        queue=[dict(frame_id=9,poll_id=8,device_id=1,at=STAMP)]
        with patch.object(bulk.replay,"existing_evidence",return_value=set()), \
             patch.object(bulk.replay,"candidates",return_value=[binding]), \
             patch.object(bulk.worker,"verified_frame",return_value=frame), \
             patch.object(bulk,"Timeline") as timeline, \
             patch.object(bulk,"decode_binding",return_value=None):
            timeline.return_value.strict.return_value={"18":49250}
            result=bulk.plan(db,queue,strict_only=True)
            self.assertEqual(result[0][2:5],([],[],None))
            timeline.return_value.brackets.assert_not_called()
        db.rollback.assert_called_once()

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


    def test_previous_revision_is_protected(self):
        cur=MagicMock()
        f={"frame_id":12642,"poll_id":12400,"device_id":2,"captured_at_utc":STAMP}
        b={"field_id":180,"field_key":"p3_0180","mapping_revision":"new","signal_id":None}
        other=dict(b,field_id=181,field_key="p3_0181")
        v={"words":[1000],"value_decimal":100,"value_text":None,"mapping_revision":"new"}
        old={"field_id":180,"frame_id":12642,"poll_id":12400,"mapping_revision":"old",
             "signal_id":None,"quality":"good","ingest_source":"rakurs_verified_decoder"}
        cur.fetchall.return_value=[old]
        strict,bracket,protected=bulk.partition_occupied(cur,f,[(b,v),(other,v)],[])
        self.assertEqual(strict,[(other,v)])
        self.assertEqual(bracket,[])
        self.assertEqual(protected[0]["kind"],"previous_revision")
        self.assertEqual(protected[0]["differences"],["mapping_revision"])
        self.assertFalse(protected[0]["equivalence_verified"])
        self.assertEqual(protected[0]["existing"],old)
        self.assertTrue(cur.execute.call_args.args[0].startswith("SELECT "))

    def test_approved_variant_keeps_actual_revision_in_conflict_report(self):
        cur=MagicMock()
        f={"frame_id":9,"poll_id":8,"device_id":1,"captured_at_utc":STAMP}
        b={"field_id":180,"field_key":"p3_0180","mapping_revision":"base","signal_id":None}
        v={"words":[1000],"value_decimal":100,"value_text":None,"mapping_revision":"variant"}
        cur.fetchall.return_value=[{"field_id":180,"frame_id":9,"poll_id":8,
            "mapping_revision":"base","signal_id":None,"quality":"good","ingest_source":"rakurs_verified_decoder"}]
        strict,bracket,protected=bulk.partition_occupied(cur,f,[(b,v)],[])
        self.assertEqual((strict,bracket),([],[]))
        self.assertEqual(protected[0]["proposed_revision"],"variant")
        self.assertEqual(protected[0]["differences"],["mapping_revision"])
        self.assertFalse(protected[0]["equivalence_verified"])

    def test_other_origin_is_not_equivalent(self):
        cur=MagicMock()
        f={"frame_id":9,"poll_id":8,"device_id":2,"captured_at_utc":STAMP}
        b={"field_id":180,"field_key":"p3_0180","mapping_revision":"new","signal_id":None}
        v={"words":[1000],"value_decimal":100,"value_text":None,"mapping_revision":"new"}
        cur.fetchall.return_value=[{"field_id":180,"frame_id":7,"poll_id":6,
            "mapping_revision":"new","signal_id":None,"quality":None,"ingest_source":None}]
        strict,bracket,protected=bulk.partition_occupied(cur,f,[],[(b,v)])
        self.assertEqual((strict,bracket),([],[]))
        self.assertEqual(protected[0]["kind"],"other_occupied_evidence")
        self.assertFalse(protected[0]["equivalence_verified"])

    def test_partial_write_keeps_conflict_unmodified(self):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value={"last_poll_id":100}
        f={"frame_id":9,"poll_id":8,"device_id":2,"captured_at_utc":STAMP}
        b={"field_id":180,"field_key":"p3_0180","mapping_revision":"new","signal_id":None,"enabled":1}
        other=dict(b,field_id=181,field_key="p3_0181")
        v={"words":[1000],"value_decimal":100,"value_text":None,"mapping_revision":"new"}
        old={"field_id":180,"frame_id":9,"poll_id":8,"mapping_revision":"old",
             "signal_id":None,"quality":"good","ingest_source":"rakurs_verified_decoder"}
        cur.fetchall.side_effect=[[b,other],[b,other],[old]]
        protected=[]
        with patch.object(bulk.replay,"existing_evidence",return_value=set()), \
             patch.object(bulk.replay,"candidates",return_value=[b,other]), \
             patch.object(bulk,"write_decoded_frame",return_value=1) as writer:
            result=bulk.apply_frame(db,(f,[b,other],[(b,v),(other,v)],[],None,""),protected)
        self.assertEqual(result,(1,0))
        writer.assert_called_once_with(db,f,[(other,v)])
        self.assertEqual(len(protected),1)
        db.commit.assert_called_once()
        db.rollback.assert_not_called()

    def test_all_occupied_rolls_back_without_writing(self):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value={"last_poll_id":100}
        f={"frame_id":9,"poll_id":8,"device_id":2,"captured_at_utc":STAMP}
        b={"field_id":180,"field_key":"p3_0180","mapping_revision":"new","signal_id":None,"enabled":1}
        v={"words":[1000],"value_decimal":100,"value_text":None,"mapping_revision":"new"}
        old={"field_id":180,"frame_id":9,"poll_id":8,"mapping_revision":"old",
             "signal_id":None,"quality":"good","ingest_source":"rakurs_verified_decoder"}
        cur.fetchall.side_effect=[[b],[b],[old]]
        protected=[]
        with patch.object(bulk.replay,"existing_evidence",return_value=set()), \
             patch.object(bulk.replay,"candidates",return_value=[b]), \
             patch.object(bulk,"write_decoded_frame") as writer:
            result=bulk.apply_frame(db,(f,[b],[(b,v)],[],None,""),protected)
        self.assertEqual(result,(0,0))
        writer.assert_not_called()
        self.assertEqual(len(protected),1)
        db.rollback.assert_called_once()
        db.commit.assert_not_called()


if __name__=="__main__":
    unittest.main()
