"""Transient MySQL recovery and transactional checkpoint regression tests."""
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
import pymysql

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone import decoder_worker as worker

class DecoderRecoveryTests(unittest.TestCase):
    def test_rollback_error_does_not_mask_original(self):
        db=MagicMock()
        primary=pymysql.err.OperationalError(2013,"lost")
        db.cursor.return_value.__enter__.return_value.execute.side_effect=primary
        db.rollback.side_effect=pymysql.err.InterfaceError(0,"")
        with self.assertRaises(pymysql.err.OperationalError) as caught:
            worker.step(db)
        self.assertIs(caught.exception,primary)
        db.commit.assert_not_called()

    def test_retry_reconnects_and_reduces_batch(self):
        db1,db2=MagicMock(),MagicMock()
        db1.close.side_effect=pymysql.err.InterfaceError(0,"")
        with patch.object(worker,"connect",side_effect=[db1,db2]) as conn, \
             patch.object(worker,"step",side_effect=[pymysql.err.OperationalError(2013,"lost"),(15,42)]) as step, \
             patch.object(worker.time,"sleep") as sleep:
            self.assertEqual(worker.run_batch(),(15,42))
        self.assertEqual(conn.call_count,2)
        self.assertEqual([c.kwargs["batch_size"] for c in step.call_args_list],[64,32])
        db1.close.assert_called_once()
        db2.close.assert_called_once()
        sleep.assert_called_once_with(1)

    def test_connect_failure_is_retried(self):
        db=MagicMock()
        with patch.object(worker,"connect",side_effect=[pymysql.err.OperationalError(2003,"offline"),db]), \
             patch.object(worker,"step",return_value=(0,0)) as step, \
             patch.object(worker.time,"sleep"):
            self.assertEqual(worker.run_batch(),(0,0))
        step.assert_called_once_with(db,batch_size=32)

    def test_auth_and_integrity_fail_closed(self):
        for error in (pymysql.err.OperationalError(1045,"denied"),worker.DecodeError("bad frame"),
                      pymysql.err.IntegrityError(1062,"conflicting evidence")):
            db=MagicMock()
            with patch.object(worker,"connect",return_value=db) as conn, \
                 patch.object(worker,"step",side_effect=error), \
                 patch.object(worker.time,"sleep") as sleep:
                with self.assertRaises(type(error)) as caught:worker.run_batch()
            self.assertIs(caught.exception,error)
            conn.assert_called_once()
            db.close.assert_called_once()
            sleep.assert_not_called()

    def test_retry_is_bounded(self):
        with patch.object(worker,"connect",side_effect=pymysql.err.OperationalError(2013,"lost")) as conn, \
             patch.object(worker.time,"sleep") as sleep:
            with self.assertRaises(pymysql.err.OperationalError):worker.run_batch()
        self.assertEqual(conn.call_count,5)
        self.assertEqual([c.args[0] for c in sleep.call_args_list],[1,2,4,8])

    def test_batch_validation(self):
        db=MagicMock()
        for size in (0,65,True):
            with self.assertRaises(ValueError):worker.step(db,batch_size=size)
        db.begin.assert_not_called()

if __name__=="__main__":
    unittest.main()
