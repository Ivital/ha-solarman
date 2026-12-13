from datetime import date,datetime,timedelta
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import archive_integrity as ai
from test_rakurs_v100_wide_snapshot import fixture

T=datetime(2026,12,11,22)


def poll(i, t, failure=None, slot=1):
    return dict(poll_id=i, poll_uid=f"v100p_{i:032x}_0{slot}", observed_at_utc=T+timedelta(seconds=t),
                captured_at_utc=T+timedelta(seconds=t),device_id=slot,slave_id=slot,
                function_code=3, start_address=584,requested_count=125,ingest_source="rakurs_full_scan",
                transport="gateway",fingerprint_poll_id=i,frame_id=10+i,
                status="partial" if failure else "complete",quality="partial" if failure else "good",
                request_count=1,response_count=int(not failure),exception_count=int(bool(failure)),
                frame_status="timeout" if failure else "ok",error_code=failure)


class ChannelTests(unittest.TestCase):
    def test_runs_and_no_implicit_recovery_at_boundary(self):
        error="TCP_RECEIVE_TIMEOUT"
        rows=[poll(1,0),poll(2,11,error),poll(3,56,"TCP_CONNECT_TIMEOUT"),poll(4,62),
              poll(5,72,error),poll(6,118,error)]
        summary, ok, runs=ai.channel_summary(1,rows,T,T+timedelta(seconds=120))
        self.assertEqual([len(ok),summary["rejected"],summary["runs"]],[2,4,3])
        self.assertEqual(summary["codes"],{error:3,"TCP_CONNECT_TIMEOUT":1})
        self.assertEqual(summary["longest_gap_s"],62)
        self.assertEqual([x["attempts"] for x in runs],[2,1,1])
        self.assertEqual([x["state"] for x in runs],["success_observed","unconfirmed","unconfirmed"])
        self.assertEqual(runs[0]["next_success"],rows[3]["observed_at_utc"])
        self.assertIsNone(runs[2]["next_success"])

    def test_unverified_poll_does_not_end_failure(self):
        for patch in (dict(fingerprint_poll_id=None),dict(slave_id=2),dict(frame_id=None),
                      dict(response_count=0),dict(start_address=600),dict(captured_at_utc=T)):
            rows=[poll(1,0,"TCP_RECEIVE_TIMEOUT"),dict(poll(2,10),**patch)]
            summary,ok,runs=ai.channel_summary(1,rows,T,T+timedelta(seconds=12))
            self.assertFalse(ok)
            self.assertEqual(summary["rejected"],2)
            self.assertIsNone(runs[0]["next_success"])

    def test_reject_duplicate_wrong_day_and_overflow(self):
        for rows in ([poll(1,0),poll(1,1)], [poll(2,60)], [poll(1,3),poll(2,1)]):
            with self.assertRaises(ValueError):
                ai.channel_summary(1,rows,T,T+timedelta(seconds=60))
        with self.assertRaises(ValueError):
            list(ai.channel_rows(Mock(return_value=[None]*(ai.CHANNEL_ROWS+1)),1,T,T+timedelta(hours=1)))

    def test_consistent_snapshot_local_day_and_physical_uid(self):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value={"utc":T+timedelta(hours=1)}
        cur.fetchall.side_effect=[[poll(1,0),poll(2,10),poll(3,20)],
                                  [poll(1,2,slot=2),poll(2,12.000001,slot=2),poll(4,21,slot=2)]]
        r=ai.channel_day(db,fixture(True)[0],date(2026,12,12))
        self.assertFalse(r["complete_day"])
        self.assertFalse(r["wire_replayed"])
        self.assertEqual(r["start"],T)
        self.assertEqual(r["pair"],dict(common=2,only_1=1,only_2=1,late=1,reversed=0,max_abs_s=2.000001,limit_s=2))
        self.assertIn("READ ONLY",cur.execute.call_args_list[1].args[0])
        db.rollback.assert_called_once()

    def test_dst_and_empty_vs_unavailable(self):
        for day,hours in ((date(2026,3,29),23),(date(2026,10,25),25)):
            db=MagicMock()
            cursor=db.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value={"utc":T}
            cursor.fetchall.return_value=[]
            report=ai.channel_day(db,fixture(True)[0],day)
            self.assertEqual(report["end"]-report["start"],timedelta(hours=hours))
            self.assertEqual(report["state"],"empty")
            cursor.fetchall.side_effect=TimeoutError
            with self.assertRaises(TimeoutError):
                ai.channel_day(db,fixture(True)[0],day)
            self.assertEqual(db.rollback.call_count,2)
