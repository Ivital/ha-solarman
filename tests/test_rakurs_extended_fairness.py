"""Pure/offline scheduling tests: no actual hardware or SQL connection."""
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import MagicMock, patch
from standalone import full_register_scan as scan


class ExtendedFairnessTests(unittest.TestCase):
    def test_seed_prioritizes_unseen_without_claiming_observation(self):
        state=scan.Sweep()
        state.queue=deque([(10000,8,0),(10008,8,0),(10392,1,0),(10412,8,0)])
        state.seed_extended([
            dict(start_address=10000,requested_count=8,age_seconds=60),
            dict(start_address=10008,requested_count=8,age_seconds=120),
        ],1000)
        self.assertEqual(state.next(1000,extended=True),(10412,8))
        self.assertEqual(state.next(1000,extended=True),(10392,1))
        self.assertEqual(state.next(1000,extended=True),(10008,8))
        self.assertEqual(state.observed,set())
        self.assertEqual(state.attempted,set())

    def test_ordinary_queue_order_unchanged(self):
        state=scan.Sweep()
        state.queue=deque([(10,1,0),(10000,8,0),(20,1,0),(10008,8,0),(30,1,0)])
        self.assertEqual(state.next(100,extended=True),(10000,8))
        self.assertEqual([x for x in state.queue if x[0]<10000],
                         [(10,1,0),(20,1,0),(30,1,0)])

    def test_retry_is_fair_and_never_permanently_excluded(self):
        state=scan.Sweep()
        state.queue=deque([(10000,8,0),(10008,8,0)])
        self.assertEqual(state.next(100,extended=True),(10000,8))
        state.result(10000,8,"timeout",None,100)
        self.assertEqual(state.next(100,extended=True),(10008,8))
        state.result(10008,8,"timeout",None,101)
        self.assertIsNone(state.next(102,extended=True))
        self.assertEqual(state.next(3701,extended=True),(10000,8))
        state.result(10000,8,"ok",None,3701)
        self.assertEqual(state.next(3702,extended=True),(10008,8))
        self.assertEqual(state.observed,set(range(10000,10008)))

    def test_overlap_prefers_new_addresses_then_exact_layout(self):
        state=scan.Sweep()
        state.queue=deque([(10070,8,0),(10072,8,0),(10108,8,0)])
        state.seed_extended([dict(start_address=10070,requested_count=8,age_seconds=1)],100)
        self.assertEqual(state.next(100,extended=True),(10108,8))
        self.assertEqual(state.next(100,extended=True),(10072,8))

    def test_invalid_future_or_stale_hints_do_not_seed(self):
        state=scan.Sweep()
        state.seed_extended([
            dict(start_address=10000,requested_count=8,age_seconds=-1),
            dict(start_address=10008,requested_count=8,age_seconds=700000),
            dict(start_address=10084,requested_count=1,age_seconds=0),
        ],100)
        self.assertEqual(state.extended_seen,set())

    def test_archive_query_bounded_and_per_device(self):
        db=MagicMock()
        cursor=db.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value=[dict(start_address=10000,requested_count=8,age_seconds=60)]
        state=scan.Sweep()
        with patch.object(scan,"monotonic",return_value=100):
            self.assertTrue(scan.seed_extended_history(db,{"id":2,"device_key":"d2"},state))
        sql,params=cursor.execute.call_args.args
        self.assertEqual(params,(2,))
        self.assertIn("MAX_EXECUTION_TIME(1500)",sql)
        self.assertIn("FROM rakurs_extended_scan_history_v1",sql)
        self.assertNotIn("rakurs_modbus_frames",sql)
        migration=(Path(__file__).resolve().parents[1]/"deploy/rakurs/extended_scan_history_v1.sql").read_text()
        for fragment in ("SQL SECURITY DEFINER","ALGORITHM=TEMPTABLE", "INTERVAL 7 DAY", "device_id IN (1,2)", "GROUP BY device_id, start_address, requested_count"):
            self.assertIn(fragment,migration)
        self.assertNotIn("response_bytes",migration)
        self.assertNotIn("SELECT *",migration)
        self.assertIn("LIMIT 513",sql)
        self.assertEqual(state.extended_seen,set(range(10000,10008)))
        self.assertTrue(state.extended_history_ready)
        cursor.fetchall.return_value=[{}]*513
        state=scan.Sweep()
        self.assertFalse(scan.seed_extended_history(db,{"id":2,"device_key":"d2"},state))
        self.assertFalse(state.extended_history_ready)


if __name__=="__main__":
    unittest.main()
