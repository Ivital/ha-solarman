"""No waiting on an archived failure, no invented alternate poll or recovered sample."""
from contextlib import redirect_stdout
from datetime import timedelta
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import archive_integrity as ai, paired_history as ph, paired_snapshot as ps
from test_rakurs_v100_wide_snapshot import fixture
from test_rakurs_v100_paired_history import pack_raw
import manual_rakurs_v166_pair_integrity as operator


class PairIntegrity(unittest.TestCase):
    def setUp(self):
        self.devices, self.batch, self.frames, self.raw, self.evidence, self.now = fixture(True)
        self.polls = [dict(f, status="complete", frame_status="ok", fingerprint_poll_id=f["poll_id"])
                      for f in self.frames]
        self.point = dict(batch_id=self.batch, at=self.frames[0]["captured_at_utc"], state="available")

    def test_failed_partial_capture_stops_without_sleep_or_raw_query(self):
        for patch in (dict(poll_status="partial"), dict(quality="partial"), dict(status="timeout"),
                      dict(request_count=2, response_count=2), dict(exception_count=1), dict(response_count=0)):
            failed = dict(self.frames[0], **patch)
            query = Mock(side_effect=[[{"poll_uid":failed["poll_uid"]}], [failed]])
            pause = Mock()
            report = ps.load_live_paired_snapshot(query, self.devices, clock=lambda:self.now, pause=pause)
            self.assertEqual(report["state"], "archived_poll_failed")
            self.assertEqual(query.call_count, 2)
            pause.assert_not_called()

    def test_failed_poll_cannot_be_accepted_by_history(self):
        self.frames[1]["response_count"] = 0
        discovered = [dict(poll_uid=f["poll_uid"], observed_at_utc=f["captured_at_utc"]) for f in self.frames]
        query = Mock(side_effect=[discovered, self.frames, pack_raw(self.raw), self.evidence])
        result = ph.load_points(query, self.devices, self.now-timedelta(minutes=1), self.now)
        self.assertEqual(result["complete_points"], 0)
        self.assertEqual(result["points"][0]["state"], "archived_poll_failed")
        self.assertIsNone(result["points"][0]["totals"])

    def test_uid_query_bounded_and_preserves_failed_frames(self):
        query = Mock(return_value=self.polls)
        rows = ai.poll_details(query, [self.batch, self.batch])
        sql, params = query.call_args.args
        self.assertIn("LEFT JOIN rakurs_modbus_frames",sql)
        self.assertEqual(params,tuple(r["poll_uid"] for r in rows)+(5,))
        query.return_value = rows+[rows[0]]
        with self.assertRaises(ValueError):
            ai.poll_details(query,[self.batch])
        with self.assertRaises(ValueError):
            ai.poll_details(query,[f"v100p_{i:032x}" for i in range(257)])

    def test_diagnostic_reason_and_failed_sequence(self):
        self.polls[1].update(status="partial", frame_status="error", error_code="TCP_RECEIVE_ECONNRESET")
        result = ai.summarize([self.point], self.polls[:2], self.now-timedelta(minutes=1), self.now)
        self.assertEqual(result["failure_counts"], {"TCP_RECEIVE_ECONNRESET":1})
        self.assertEqual(result["verified_batches"], 0)
        row = result["batches"][0]
        self.assertEqual(row["missing_sequences"], [3,4])
        self.assertEqual(row["frame_ids"], [1,2])
        self.assertEqual(row["failures"][0]["slot"], 2)
        self.assertEqual(row["failures"][0]["address"],584)
        self.polls[1]["error_code"]="TCP_RECEIVE_PRIVATE"
        self.assertEqual(ai.failure_code(self.polls[1]), "frame_error")

    def test_pair_and_total_skew_limits_are_independent(self):
        start = self.point["at"]
        for seconds, reason in [([0,2,3,5],"verified_batch"), ([0,1,4,5.1],"time_alignment_rejected"),
                                ([0,2.01,3,4],"time_alignment_rejected"),([0,1,.9,2],"time_alignment_rejected")]:
            for p,t in zip(self.polls,seconds):
                p["captured_at_utc"]=start+timedelta(seconds=t)
            self.assertEqual(ai.classify(self.point,self.polls), reason)
        self.assertNotEqual(ai.classify(self.point,[]),"verified_batch")
        self.assertEqual(ai.classify(self.point,self.polls[:-1]),"frame_missing_or_rejected")

    def test_csv_unmatched_and_rejected_are_not_added_twice(self):
        a, b = self.polls[:2]
        a["captured_at_utc"]=operator.START
        b.update(captured_at_utc=operator.START+timedelta(seconds=1), frame_status="timeout",
                 status="partial", response_count=0, error_code="TCP_RECEIVE_TIMEOUT")
        stream=StringIO("slot,poll_id,frame_id,captured_utc,poll_uid,invalid\n"
                        f"1,1,1,2026-12-11T22:00:00Z,{a['poll_uid']},\n"
                        "2,2,2,2026-12-11T22:00:01Z,,invalid_metadata\n")
        valid, rejected, _ = operator.read_export(stream)
        query = Mock(side_effect=[[dict(id=2,poll_uid=b["poll_uid"])],[a,b]])
        with redirect_stdout(StringIO()) as out:
            self.assertTrue(operator.reconcile(query,valid,rejected))
        self.assertIn('"unique_affected_batches": 1', out.getvalue())
        self.assertIn('"counterpart_rejected": 1', out.getvalue())
        self.assertIn('2/TCP_RECEIVE_TIMEOUT',out.getvalue())
        query.side_effect = [[dict(id=2,poll_uid=b["poll_uid"])],[a,dict(b,frame_id=666)]]
        with self.assertRaisesRegex(ValueError,"CSV"):
            operator.reconcile(query,valid,rejected)
