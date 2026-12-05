"""V91 acceptance logic: no plant commands, no synthetic production data."""
from datetime import datetime,timedelta
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import accept_v91_capture as m

T=datetime(2026,12,5,9)
class AcceptanceTests(unittest.TestCase):
    def test_complete_current_evidence_exact_span(self):
        d=dict(id=1,serial_number="fixture")
        with patch.object(m,"read_rows",return_value=[{"field_key":k} for k in m.BATTERY_KEYS]) as read:
            self.assertTrue(m.complete_evidence(None,d,12,m.BATTERY_KEYS,(587,8)))
            sql,args=read.call_args.args[1:]
            self.assertEqual(args,(1,12,"fixture",587,8))
            self.assertIn("b.mapping_revision=e.mapping_revision",sql)
            self.assertIn("f.captured_at_utc=e.observed_at_utc",sql)
            self.assertIn("f.start_address=%s AND f.requested_count=%s",sql)
            read.return_value=[{"field_key":"p3_0156"}]
            self.assertFalse(m.complete_evidence(None,d,12,m.BATTERY_KEYS,(587,8)))

    def test_complete_pair_rejects_split_or_late(self):
        a=dict(stamp=T,frame_id=1)
        b=dict(stamp=T+timedelta(seconds=15),frame_id=2,vi_sum_w=500)
        self.assertEqual(m.closest_complete([a],[b])[2],15)
        self.assertIsNone(m.closest_complete([a],[dict(b,stamp=T+timedelta(seconds=15,microseconds=1))]))
        self.assertIsNone(m.closest_complete([a],[dict(stamp=T,frame_id=2)]))

if __name__=="__main__":unittest.main()
