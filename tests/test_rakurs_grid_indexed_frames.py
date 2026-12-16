"""Preserve rejected poll denominator, exact identity and original quality."""
from datetime import datetime,timedelta
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import archive_integrity as ai

class IndexedGridTests(unittest.TestCase):
    def test_exact_field_attachment_and_rejected_polls(self):
        start=datetime(2026,12,16,10)
        end=start+timedelta(hours=1)
        t=[start+timedelta(seconds=i*15) for i in range(3)]
        polls=[{"poll_id":i+1,"poll_uid":"v100p_"+str(i+1)*32+"_01",
                "observed_at_utc":stamp,"frame_id":(i+101 if i!=1 else None)}
               for i,stamp in enumerate(t)]
        fields=[{"poll_id":1,"frame_id":101,"observed_at_utc":t[0],"value_decimal":Decimal(0)},
                {"poll_id":2,"frame_id":102,"observed_at_utc":t[1],"value_decimal":Decimal(230)},
                {"poll_id":3,"frame_id":999,"observed_at_utc":t[2],"value_decimal":Decimal(230)}]
        bindings={"p3_0162":{"field_id":91,"signal_id":21}}
        calls=[]
        def query(sql,params):
            calls.append((sql,params))
            return polls if "p.id AS poll_id" in sql else fields
        with patch("standalone.verified_decode.revision_filter",return_value=("e.mapping_revision=%s",("a"*64,))):
            result=ai.grid_day_indexed_frames(query,1,bindings,start,end)
        self.assertEqual(len(calls),2)
        self.assertIn("s.field_id=%s",calls[1][0])
        self.assertIn("s.quality='good'",calls[1][0])
        self.assertIn("e.signal_id <=> %s",calls[1][0])
        self.assertEqual(calls[1][1][1:6],(21,1,91,start,end))
        self.assertEqual([r["l1"] for r in result.values()],[Decimal(0),None,None])
        report=ai.grid_records(result.values())
        self.assertEqual(report["observed"],3)
        self.assertEqual(report["rejected"],1)
        self.assertEqual(report["records"][0]["v0"],Decimal(0))
        self.assertIsNone(report["records"][1]["v0"])
    def test_duplicate_cycle_fails_closed(self):
        start=datetime(2026,12,16,10)
        row={"poll_id":1,"poll_uid":"v100p_"+"a"*32+"_01","observed_at_utc":start,"frame_id":1}
        with self.assertRaisesRegex(ValueError,"Inconsistent daily cycle"):
            ai.grid_day_indexed_frames(lambda *args:[row,row],1,{},start,start+timedelta(hours=1))

if __name__=="__main__":
    unittest.main()
