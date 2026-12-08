"""Physical historical batch coordinates and explicit gaps."""
from datetime import timedelta
import copy
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import paired_history as ph
from test_rakurs_v100_wide_snapshot import fixture

class PairedHistoryTest(unittest.TestCase):
    def test_both_layouts_historical_times_preserved(self):
        for wide in (False,True):
            d,b,f,r,e,now=fixture(wide)
            lo=now-timedelta(days=1)
            point=ph.project(d,b,f,r,e,lo,now)
            self.assertEqual(point["state"],"available")
            self.assertEqual(point["at"],f[0]["captured_at_utc"])
            self.assertEqual(point["last_at"],f[-1]["captured_at_utc"])
            self.assertFalse(point["aggregation_verified"])
            self.assertEqual(point["devices"][1]["channels"]["battery_soc"]["observed_at_utc"],f[1]["captured_at_utc"])
            self.assertEqual(point["totals"]["pv_power"],3)
            self.assertEqual(point["bms_current"]["value"],40)

    def test_boundary_and_missing_evidence_are_explicit_gaps(self):
        d,b,f,r,e,now=fixture(True)
        self.assertEqual(ph.project(d,b,f,r,e,f[1]["captured_at_utc"],now)["state"],"boundary_incomplete")
        for key in ("p3_0155","p3_0220","p3_0184"):
            missing=[x for x in e if not (x["field_key"]==key and x["device_id"]==2)]
            point=ph.project(d,b,f,r,missing,now-timedelta(minutes=1),now)
            self.assertNotEqual(point["state"],"available")
            self.assertIsNone(point["totals"])

    def test_crc_and_duplicate_evidence_rejected(self):
        d,b,f,r,e,now=fixture(True)
        f[0]["response_bytes"]=f[0]["response_bytes"][:-1]+bytes([f[0]["response_bytes"][-1]^1])
        point=ph.project(d,b,f,r,e,now-timedelta(minutes=1),now)
        self.assertEqual(point["state"],"wire_verification_failed")
        d,b,f,r,e,now=fixture(True)
        point=ph.project(d,b,f,r,e+[e[0]],now-timedelta(minutes=1),now)
        self.assertEqual(point["state"],"duplicate_field_evidence")

    def test_bulk_query_retains_incomplete_new_batch(self):
        d,b,f,r,e,now=fixture(True)
        incomplete="v100p_"+"c"*32
        partial=dict(f[0],poll_uid=incomplete+"_01",frame_id=99,poll_id=99,
                     captured_at_utc=now-timedelta(milliseconds=100))
        discovered=[dict(poll_uid=x["poll_uid"],observed_at_utc=x["captured_at_utc"]) for x in f+[partial]]
        replies=iter([discovered,f+[partial],r,e])
        calls=[]
        def query(sql,args):
            calls.append((sql,args))
            return next(replies)
        result=ph.load_points(query,d,now-timedelta(minutes=10),now)
        self.assertEqual(result["complete_points"],1)
        self.assertEqual(result["excluded_batches"],1)
        self.assertEqual([p["state"] for p in result["points"]],["available","incomplete_batch"])
        self.assertEqual(len(calls),4)
        self.assertIn("FORCE INDEX (ix_modbus_poll_device_time)",calls[0][0])
        self.assertEqual(calls[0][1][:2],(1,2))
        self.assertIn("FORCE INDEX (fk_decoder_evidence_frame)",calls[3][0])
        self.assertIn("STRAIGHT_JOIN rakurs_decoder_bindings",calls[3][0])

    def test_empty_and_oversized_windows(self):
        d,b,f,r,e,now=fixture(True)
        report=ph.load_points(lambda *a:[],d,now-timedelta(minutes=10),now)
        self.assertEqual(report["points"],[])
        self.assertEqual(report["state"],"unavailable")
        with self.assertRaises(ValueError):
            ph.load_points(lambda *a:[],d,now-timedelta(minutes=11),now)

    def test_bounds_and_bad_uid_fail_closed(self):
        d,b,f,r,e,now=fixture(True)
        with self.assertRaises(ValueError):
            ph.load_points(lambda *a:[{"poll_uid":"v100p_bad","observed_at_utc":now}],d,now-timedelta(minutes=1),now)
        with self.assertRaises(ValueError):
            ph.load_points(lambda *a:[{}]*(ph.MAX_BATCHES*8+1),d,now-timedelta(minutes=1),now)

if __name__=="__main__":
    unittest.main(verbosity=2)
