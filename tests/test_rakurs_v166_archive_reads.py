"""Exercise the archive-only continuation, including interrupted and misordered reads."""
from datetime import datetime,timedelta
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock,patch

ROOT=Path(__file__).resolve().parents[1]/"deploy/rakurs"
sys.path.insert(0,str(ROOT))
import manual_rakurs_v166_trace as trace
from test_rakurs_v166_registers import frame

LO=datetime(2026,11,29,22)
END=datetime(2026,12,13,15,16,51,723111)


class ArchiveReads(unittest.TestCase):
    def setUp(self):
        self.failed=set()
        self.fixture={
            5:(1,END-timedelta(seconds=2)), 6:(2,END), 7:(1,LO),
            8:(1,LO-timedelta(microseconds=1)), 9:(1,END-timedelta(seconds=2)),
            12:(2,LO+timedelta(hours=1)),16:(2,LO+timedelta(days=10))}
        self.interrupt=set()

    def query(self,sql,args):
        def interrupt(stage):
            if stage in self.interrupt and stage not in self.failed:
                self.failed.add(stage)
                raise RuntimeError(3024,"synthetic timeout")
        if sql==trace.BOUNDS_SQL:
            interrupt("bounds")
            slot,start,end=args
            ids=[i for i,(s,stamp) in self.fixture.items() if s==slot and start<=stamp<end]
            return [dict(n=len(ids),first_id=min(ids,default=None),last_id=max(ids,default=None))]
        if sql==trace.CANDIDATE_SQL:
            interrupt("scan")
            a,b,lo,hi=args
            return [dict(frame_id=i,device_id=s,captured_at_utc=stamp,frame_digest="a"*64)
                    for i,(s,stamp) in self.fixture.items() if a<=i<b and lo<=stamp<hi]
        if "f.request_bytes" in sql:
            interrupt("details")
            return [dict(frame(10048),device_id=self.fixture[i][0],captured_at_utc=self.fixture[i][1],
                         frame_id=i,poll_id=i+100,fingerprint_poll_id=i+100) for i in reversed(args)]
        self.assertIn("FROM rakurs_modbus_register_samples",sql)
        interrupt("words")
        return [dict(poll_id=p,frame_id=p-100,device_id=self.fixture[p-100][0],observed_at_utc=self.fixture[p-100][1],
                     function_code=3,register_address=10048,raw_uint16=0,quality="good",
                     ingest_source="rakurs_full_scan") for p in args]

    def test_split_at_all_stages_same_timestamp_and_late_inserts(self):
        self.interrupt={"bounds","scan","details","words"}
        reader=trace.ArchiveReader(self.query)
        ids,totals=reader.candidates(LO,END)
        self.assertEqual(set(ids),{5,7,9,12,16})
        self.assertEqual([sum(x.values()) for x in totals.values()],[3,2])
        self.assertEqual(len(totals[1]),14)
        records=list(reader.records(ids))
        self.assertEqual({r["frame_id"] for r in records},set(ids))
        self.assertEqual(len(records),5)
        self.assertTrue(all(r["retained"]=="1:27400000" for r in records))
        self.assertEqual(reader.timeouts,{k:1 for k in self.interrupt})

    def test_incomplete_never_empty(self):
        reader=trace.ArchiveReader(Mock(side_effect=RuntimeError(3024)))
        with self.assertRaisesRegex(trace.Incomplete,"mysql_3024"):
            list(reader.records({5:self.fixture[5]}))
        reader=trace.ArchiveReader(Mock(side_effect=RuntimeError(1142)))
        with self.assertRaises(RuntimeError):
            reader.candidates(LO,END)
        with self.assertRaisesRegex(trace.Incomplete,"deadline"):
            trace.ArchiveReader(self.query,budget=0).candidates(LO,END)
        with self.assertRaisesRegex(ValueError,"cardinality"):
            list(trace.ArchiveReader(lambda *_:[]).records({5:self.fixture[5]}))

    def test_wrong_slot_raw_words_cannot_validate_reply(self):
        def corrupt(sql,args):
            rows=self.query(sql,args)
            if "FROM rakurs_modbus_register_samples" in sql:
                rows[0]["device_id"]=2
            return rows
        reader=trace.ArchiveReader(corrupt)
        from standalone.archive_integrity import extended_outcome
        row,=reader.records({5:self.fixture[5]})
        self.assertEqual(extended_outcome(row,1),"unverified")

    def test_scope_missing_days_and_time_order(self):
        def read(sql,args=()):
            if "FROM rakurs_modbus_fields" in sql:
                all_fields=json.loads((ROOT/"modbus_full_catalog.json").read_text())["field_definitions"]
                return [dict(field_key=f["key"],group_name=f["group"],field_name=f["name"],registers_json=f["registers"])
                        for f in all_fields]
            if "FROM rakurs_device_settings" in sql:
                return [dict(device_id=s,transport="rtu_tcp",enabled=1,verified_connection=1) for s in (1,2)]
            return self.query(sql,args)
        web=Mock()
        web.rows.side_effect=read
        with patch.object(trace,"emit") as messages:
            # The second device receives a frame from the wrong slave.
            with self.assertRaisesRegex(trace.Incomplete,"unverified_historical_requests"):
                trace.history(web,END)
        index=[c.kwargs for c in messages.call_args_list if c.args[0]=="EXTENDED_INDEX"]
        self.assertEqual(index[0]["daily"]["2026-11-30"],1)
        self.assertIsNone(index[0]["daily"]["2026-12-01"])
        self.assertEqual(index[0]["daily"]["2026-12-13"],2)
        summaries=[c.kwargs for c in messages.call_args_list if c.args[0]=="EXTENDED_HISTORY"]
        self.assertEqual(summaries[0]["last_verified_attempt_utc"],END-timedelta(seconds=2))
        self.assertEqual(summaries[0]["outcomes"],{"ok":3})
        self.assertEqual(summaries[1]["outcomes"],{"unverified":2})
        self.assertEqual(summaries[1]["answered_addresses"],0)
        self.assertEqual(summaries[0]["daily_outcomes"],{"2026-11-30":{"ok":1},"2026-12-13":{"ok":2}})

    def test_restart_at_4608_only_reads_remaining_984(self):
        from tempfile import TemporaryFile
        self.fixture={i:(1 if i<=2805 else 2,LO+timedelta(days=5,seconds=i)) for i in range(1,5593)}
        requested=[]
        def interrupted(sql,args):
            if "f.request_bytes" in sql:
                if len(requested)==4608:
                    raise trace.Incomplete("deadline")
                requested.extend(args)
            return self.query(sql,args)
        with TemporaryFile() as fp,patch.object(trace,"emit") as messages:
            first=trace.ArchiveReader(interrupted)
            ids,totals=first.candidates(LO,END)
            key=trace.archive_key("sha",LO,END,totals,ids,first.seals)
            journal=trace.Journal(fp,key)
            with self.assertRaisesRegex(trace.Incomplete,"deadline"):
                trace.read_checked(first,ids,{},journal)
            self.assertEqual(requested,list(range(1,4609)))
            self.assertEqual(first.reads["words"],24)
            fp.seek(0)
            self.assertNotIn(b"request_bytes",fp.read())
            fp.write(b'["broken"')  # interrupted next append
            requested.clear()
            reader=trace.ArchiveReader(interrupted)
            ids2,totals2=reader.candidates(LO,END)
            results={}
            trace.read_checked(reader,ids2,results,trace.Journal(fp,trace.archive_key(
                "sha",LO,END,totals2,ids2,reader.seals)))
            self.assertEqual(requested,list(range(4609,5593)))
            self.assertEqual(reader.reads,dict(bounds=28,scan=1,details=6,words=6))
            self.assertEqual(len(results),5592)
            self.assertEqual(sum(r[2]=="ok" for r in results.values()),2805)
            self.assertEqual(sum(r[2]=="unverified" for r in results.values()),2787)
            self.assertEqual(journal.recover(ids),results)
            self.assertEqual([c.kwargs["cached"] for c in messages.call_args_list
                              if c.args[0]=="EXTENDED_RESUME"],[0,4608])
            reader.seals[4]="b"*64
            self.assertFalse(trace.Journal(fp,trace.archive_key(
                "sha",LO,END,totals2,ids2,reader.seals)).recover(ids2))

    def test_checkpoint_invalid_checksum_duplicate_or_changed_membership(self):
        from tempfile import TemporaryFile
        with TemporaryFile() as fp,patch.object(trace,"emit"):
            journal=trace.Journal(fp,"key")
            batch=[[5,10048,1,"ok",None]]
            journal.append(batch)
            fp.seek(5)
            fp.write(b"X")
            self.assertEqual(journal.recover(self.fixture),{})
            journal.append(batch*2)
            self.assertEqual(journal.recover(self.fixture),{})
            journal.append(batch)
            self.assertEqual(journal.recover({}),{})

    def test_large_poll_sets_split_without_skipping_or_accepting_truncation(self):
        def overflowing(sql,args):
            if "FROM rakurs_modbus_register_samples" in sql and len(args)>1:
                return [None]*4097
            return self.query(sql,args)
        reader=trace.ArchiveReader(overflowing)
        records=list(reader.records({i:self.fixture[i] for i in (5,7,9)}))
        self.assertEqual(len(records),3)
        self.assertEqual(reader.sizes["words"],1)
        self.assertTrue(all(r["retained"]=="1:27400000" for r in records))
        with self.assertRaisesRegex(trace.Incomplete,"raw_word_limit"):
            list(trace.ArchiveReader(lambda *_:[None]*4097).batches("words",trace.WORDS_SQL,[1]))
