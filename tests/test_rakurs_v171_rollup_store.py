"""V2 storage and replay invalidation contracts; no production access."""
from datetime import date,timedelta
from decimal import Decimal as D
from pathlib import Path
import json
import sys
import unittest
from unittest.mock import MagicMock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import site_rollup as roll,site_rollup_store as store
from standalone.site_rollup_refresh import refresh

DAY=date(2026,12,9)
LO=roll.utc_midnight(DAY)
HI=roll.utc_midnight(DAY+timedelta(days=1))
SIG="a"*64

def fixture():
    elapsed=D((HI-LO).total_seconds())
    scenarios={}
    for scope in roll.SCOPES:
        totals={ch:dict(positive_kwh=D(0),negative_kwh=D(0)) for ch in roll.CHANNELS}
        totals["generator"]["positive_kwh"]=D(2)
        totals["load"]["positive_kwh"]=D(1)
        scenarios[scope]=dict(state="estimated",grid_source=scope,covered_seconds=elapsed,
            excluded_seconds=D(0),coverage_pct=D(100),totals=totals,
            incoming_kwh=D(2),outgoing_kwh=D(1),residual_kwh=D(1))
    return dict(schema=roll.SCHEMA,date=DAY.isoformat(),first=LO,last=HI,
                source_signature=SIG,source_cutoff_utc=HI+timedelta(seconds=1),scenarios=scenarios)

def bundle(row=None):
    return dict(schema=roll.SCHEMA,records=[row or fixture()])

def dbrow(row=None,dirty=False):
    r=row or fixture()
    return dict(local_day=DAY,snapshot_utc=r["source_cutoff_utc"],window_start_utc=r["first"],
        window_end_utc=r["last"],source_signature=SIG,report_json=store.canonical(r),replay_dirty=dirty)

class StoreTests(unittest.TestCase):
    def test_separate_schema_and_replay_guard(self):
        q=MagicMock(return_value=[dbrow(dirty=True)])
        valid,dirty=store.read_records(q,DAY,DAY+timedelta(days=1),HI+timedelta(minutes=1),SIG)
        self.assertEqual(valid,[])
        self.assertEqual(dirty,[DAY.isoformat()])
        sql=q.call_args.args[0]
        self.assertIn("rakurs_site_daily_rollups_v2",sql)
        self.assertIn("rakurs_historical_replay_evidence",sql)
        self.assertIn("INTERVAL 120 SECOND",sql)
        q.return_value=[dbrow()]
        valid,dirty=store.read_records(q,DAY,DAY+timedelta(days=1),HI+timedelta(minutes=1),SIG)
        self.assertEqual(len(valid),1);self.assertEqual(dirty,[])
    def test_reject_partial_historical_snapshot(self):
        r=fixture();r["last"]=HI-timedelta(minutes=1)
        for s in r["scenarios"].values():s["covered_seconds"]-=D(60)
        with self.assertRaises(ValueError):store.prepare(bundle(r))
    def test_transaction_insert_and_idempotence(self):
        db=MagicMock();c=db.cursor.return_value.__enter__.return_value
        c.fetchone.side_effect=[{"utc":HI+timedelta(minutes=1)},None]
        self.assertEqual(store.store(db,bundle())["inserted"],1)
        db.commit.assert_called_once()
        self.assertTrue(any("INSERT INTO rakurs_site_daily_rollups_v2" in x.args[0] for x in c.execute.call_args_list))
        db.reset_mock();c.fetchone.side_effect=[{"utc":HI+timedelta(minutes=1)},dbrow()]
        self.assertEqual(store.store(db,bundle())["unchanged"],1)
    def test_conflicting_snapshot_rolls_back(self):
        db=MagicMock();c=db.cursor.return_value.__enter__.return_value
        old=dbrow();old["source_signature"]="b"*64
        c.fetchone.side_effect=[{"utc":HI+timedelta(minutes=1)},old]
        with self.assertRaises(ValueError):store.store(db,bundle())
        db.rollback.assert_called_once();db.commit.assert_not_called()
    def test_day_uses_same_persisted_contract(self):
        report=roll.aggregate([fixture()],DAY,"day",HI+timedelta(minutes=1),SIG)
        self.assertEqual(report["first"],LO)
        self.assertEqual(report["last"],HI)
        self.assertEqual(report["scenarios"]["native_branch_sum"]["coverage_pct"],100)
        self.assertEqual(report["scenarios"]["master_external_ct"]["available_days"],1)
    def test_check_only_refresh_never_invokes_writer(self):
        from unittest.mock import patch
        with patch("standalone.site_rollup_refresh.datetime") as clock:
            clock.now.return_value.date.return_value=DAY+timedelta(days=1)
            invoke=MagicMock(return_value=bundle())
            result=refresh(DAY,DAY,invoke_fn=invoke)
            self.assertTrue(result["check_only"])
            self.assertIsNone(result["store"])
            invoke.assert_called_once()
            self.assertEqual(invoke.call_args.args[0],"rakurs_rollup_reader")
if __name__=="__main__":unittest.main()
