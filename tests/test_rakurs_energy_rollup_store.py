from datetime import timedelta
from pathlib import Path
import json
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import energy_rollup_store as s
from test_rakurs_energy_period_rollup import DAY, SIG, record, m


def bundle(*records):
    return json.loads(json.dumps({"schema":m.SCHEMA,
        "as_of":m.utc_midnight(DAY+timedelta(days=2)),"records":list(records)},default=str))


def old_row(row):
    return dict(zip(("snapshot_utc","window_end_utc","source_signature","report_json"),row[1:]))


class RollupStoreTests(unittest.TestCase):
    def test_prepare_rejects_duplicate_mixed_and_partial(self):
        for items in ((record(DAY),record(DAY)),
                      (record(DAY),record(DAY+timedelta(days=1),signature="b"*64)),
                      (record(DAY,hours=1),)):
            with self.assertRaises(ValueError):
                s.prepare(bundle(*items))

    def test_insert_and_idempotent_reimport(self):
        b=bundle(record(DAY))
        row=s.prepare(b)[0]
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.side_effect=[{"utc":row[1]},None]
        self.assertEqual(s.store(db,b)["inserted"],1)
        db.commit.assert_called_once()
        self.assertTrue(any("INSERT INTO" in c.args[0] for c in cur.execute.call_args_list))
        cur.reset_mock()
        cur.fetchone.side_effect=[{"utc":row[1]},old_row(row)]
        self.assertEqual(s.store(db,b)["unchanged"],1)
        self.assertFalse(any("INSERT INTO" in c.args[0] or " SET " in c.args[0]
                             for c in cur.execute.call_args_list))

    def test_older_skip_and_newer_update(self):
        b=bundle(record(DAY))
        row=s.prepare(b)[0]
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        old=old_row(row)
        old["snapshot_utc"]+=timedelta(seconds=1)
        cur.fetchone.side_effect=[{"utc":old["snapshot_utc"]},old]
        self.assertEqual(s.store(db,b)["older_skipped"],1)
        old["snapshot_utc"]=row[1]-timedelta(seconds=1)
        cur.fetchone.side_effect=[{"utc":row[1]},old]
        self.assertEqual(s.store(db,b)["updated"],1)

    def test_conflict_and_future_rollback(self):
        b=bundle(record(DAY))
        row=s.prepare(b)[0]
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        old=old_row(row)
        old["report_json"]="{}"
        cur.fetchone.side_effect=[{"utc":row[1]},old]
        with self.assertRaises(ValueError):
            s.store(db,b)
        db.rollback.assert_called_once()
        db.commit.assert_not_called()
        cur.fetchone.side_effect=[{"utc":row[1]-timedelta(seconds=1)}]
        with self.assertRaises(ValueError):
            s.store(db,b)
        self.assertEqual(db.rollback.call_count,2)

    def test_read_filters_current_signature_and_checks_payload(self):
        b=bundle(record(DAY))
        row=s.prepare(b)[0]
        stored=dict(local_day=DAY,**old_row(row))
        q=MagicMock(return_value=[stored])
        records=s.read_records(q,DAY,DAY+timedelta(days=31),row[1],SIG)
        self.assertEqual(records,b["records"])
        sql,args=q.call_args.args
        self.assertIn("source_signature=%s",sql)
        self.assertEqual(args[-2],SIG)
        stored["window_end_utc"]-=timedelta(seconds=1)
        with self.assertRaises(ValueError):
            s.read_records(q,DAY,DAY+timedelta(days=31),row[1],SIG)

if __name__=="__main__":
    unittest.main()
