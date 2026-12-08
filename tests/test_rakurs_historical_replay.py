"""V140 replay tests: no database, no equipment, no inferred identity."""
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import historical_replay as replay

STAMP=datetime(2026,12,8,19,30)
FRAME=dict(frame_id=17,poll_id=11,device_id=1,slave_id=1,
           captured_at_utc=STAMP,function_code=3,start_address=584,requested_count=125)
BINDING=dict(device_id=1,field_id=21,field_key="p3_0156",function_code=3,
             start_address=590,word_count=1,rule_json={"mode":"numeric"},
             mapping_revision="a"*64,signal_id=5,
             identity_words_json={str(i):i for i in (3,4,5,6,7,11)})
KEY=(17,21,"a"*64,5,11,1,STAMP)


class ReplayTests(unittest.TestCase):
    def test_candidate_exact_current_evidence_only(self):
        self.assertEqual(replay.candidates([BINDING],FRAME,set()),[BINDING])
        self.assertEqual(replay.candidates([BINDING],FRAME,{KEY}),[])
        self.assertEqual(replay.candidates([BINDING],FRAME,{(17,21,"b"*64,5,11,1,STAMP)}),[BINDING])
        self.assertEqual(replay.candidates([dict(BINDING,device_id=2)],FRAME,set()),[])
        self.assertEqual(replay.candidates([dict(BINDING,start_address=708,word_count=2)],FRAME,set()),[])
        self.assertEqual(replay.candidates([dict(BINDING,field_key="other")],FRAME,set(),True),[])

    def page_fixture(self):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value={"last_poll_id":30}
        cur.fetchall.side_effect=[[BINDING],[FRAME],[]]
        return db,cur

    def test_read_only_brackets_do_not_authorize_decode(self):
        db,cur=self.page_fixture()
        proof=[dict(address=i,before={"matches":True},after={"matches":True})
               for i in (3,4,5,6,7,11)]
        with patch.object(replay.worker,"verified_frame",return_value=FRAME), \
             patch.object(replay.worker,"identity_for",return_value={}), \
             patch.object(replay,"decode_binding",return_value=None) as decode, \
             patch.object(replay,"bracket_audit",return_value=proof), \
             patch.object(replay,"write_decoded_frame") as write:
            result=replay.page(db,frame_ids=(17,),brackets=True)
        decode.assert_called_once_with(BINDING,FRAME,{})
        write.assert_not_called()
        db.commit.assert_not_called()
        db.rollback.assert_called_once()
        self.assertEqual(result["stats"]["strict_decodable_fields"],0)
        self.assertEqual(result["stats"]["fully_bracketed_frames"],1)
        self.assertFalse(any("UPDATE rakurs_decoder_progress" in c.args[0]
                             for c in cur.execute.call_args_list))

    def test_apply_only_strict_result_preserves_checkpoint(self):
        db,cur=self.page_fixture()
        result_value={"state":"good"}
        with patch.object(replay.worker,"verified_frame",return_value=FRAME), \
             patch.object(replay.worker,"identity_for",return_value=BINDING["identity_words_json"]), \
             patch.object(replay,"decode_binding",return_value=result_value), \
             patch.object(replay,"write_decoded_frame",return_value=1) as write:
            result=replay.page(db,frame_ids=(17,),apply=True)
        write.assert_called_once_with(db,FRAME,[(BINDING,result_value)])
        db.commit.assert_called_once()
        self.assertEqual(result["stats"]["written"],1)
        self.assertEqual(result["changes"][0]["at"],STAMP)
        statements=[c.args[0] for c in cur.execute.call_args_list]
        self.assertTrue(any("FOR UPDATE" in s for s in statements))
        self.assertFalse(any(s.startswith("UPDATE") for s in statements))

    def test_bracket_write_forbidden(self):
        with self.assertRaises(ValueError):
            replay.page(MagicMock(),frame_ids=(17,),apply=True,brackets=True)

    def test_checkpoint_admission(self):
        db,cur=self.page_fixture()
        cur.fetchone.return_value={"last_poll_id":10}
        with self.assertRaises(ValueError):
            replay.page(db,frame_ids=(17,),apply=True)
        db.commit.assert_not_called()


if __name__=="__main__":
    unittest.main()
