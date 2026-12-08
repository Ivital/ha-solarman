"""Inventory regression: keyset bound and exact field evidence, no writes."""
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import historical_inventory as inv

STAMP=datetime(2026,12,8,19,30)
B=dict(device_id=1,field_id=21,field_key="p3_0156",function_code=3,
       start_address=590,word_count=1,rule_json={"mode":"numeric"},
       mapping_revision="a"*64,signal_id=5)
F=dict(frame_id=17,poll_id=11,device_id=1,slave_id=1,captured_at_utc=STAMP,
       function_code=3,start_address=584,requested_count=125)
F2=dict(F,frame_id=18,poll_id=12)
KEY=(17,21,"a"*64,5,11,1,STAMP)

class InventoryTests(unittest.TestCase):
    def fixture(self,rows):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value={"last_poll_id":30}
        cur.fetchall.side_effect=rows
        return db,cur

    def test_current_evidence_and_keyset(self):
        db,cur=self.fixture([[{"id":11},{"id":12}],[B],[F,F2]])
        with patch.object(inv.replay,"existing_evidence",return_value={KEY}):
            result=inv.inspect_page(db,10,25,2)
        self.assertEqual(result["after_poll"],12)
        self.assertEqual(result["through_poll"],25)
        self.assertEqual(result["missing_fields"],1)
        self.assertEqual(result["candidate_frames"][0]["frame_id"],18)
        self.assertEqual(result["candidate_frames"][0]["core_fields"],1)
        db.commit.assert_not_called()
        db.rollback.assert_called_once()
        self.assertTrue(any(c.args[-1]==(10,25,2) for c in cur.execute.call_args_list))
        self.assertFalse(any(c.args[0].startswith(("INSERT","UPDATE","DELETE")) for c in cur.execute.call_args_list))

    def test_empty_page(self):
        db,cur=self.fixture([[]])
        result=inv.inspect_page(db,25,30)
        self.assertEqual(result["after_poll"],30)
        self.assertEqual(result["candidate_frames"],[])
        db.rollback.assert_called_once()

    def test_checkpoint_guard(self):
        db,cur=self.fixture([])
        with self.assertRaises(ValueError):
            inv.inspect_page(db,0,31)

    def test_bad_page_size(self):
        with self.assertRaises(ValueError):
            inv.inspect_page(MagicMock(),0,limit=129)

if __name__=="__main__":
    unittest.main()
