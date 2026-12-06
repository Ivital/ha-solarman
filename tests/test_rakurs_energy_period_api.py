from datetime import timedelta
from decimal import Decimal as D
import unittest
from unittest.mock import MagicMock,patch
from test_rakurs_energy_period_rollup import DAY,record,devices,bindings
from standalone import energy_period_api as api
from standalone import energy_period_rollup as rollup


class PeriodAPITests(unittest.TestCase):
    def test_read_only_three_selects_and_current_provenance(self):
        ds=devices()
        bs=bindings()
        signature=rollup.source_signature(ds,bs)
        now=rollup.utc_midnight(DAY+timedelta(days=2))+timedelta(hours=1)
        records=[record(DAY,signature=signature)]
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value=[{"utc":now}]
        def select(query,dev,**kw):
            self.assertTrue(kw["common_only"])
            query("SELECT bindings")
            return {(b["device_id"],b["channel"]):b for b in bs}
        def read(query,start,end,as_of,sig):
            self.assertEqual(sig,signature)
            self.assertEqual(as_of,now)
            query("SELECT rollups")
            return records
        with patch.object(api,"select_bindings",side_effect=select),patch.object(api,"read_records",side_effect=read):
            for period in ("month","year"):
                result=api.load_period(lambda:db,ds,DAY,period,D(30))
                self.assertEqual(result["source"],"stored_daily_rollups")
                self.assertEqual(result["net_throughput_kwh"],D(3))
                self.assertEqual(result["available_days"],1)
                self.assertEqual(result["performance"]["select_calls"],3)
                self.assertEqual(result["cutoff_lag_seconds"],90000)
                self.assertFalse(result["aggregation_verified"])
        self.assertEqual(db.rollback.call_count,2)
        self.assertEqual(db.close.call_count,2)
        self.assertTrue(all(c.args[0].startswith(("SELECT ","START TRANSACTION")) for c in cur.execute.call_args_list))

    def test_mapping_failure_closes_snapshot_without_reading_rollups(self):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value=[{"utc":rollup.utc_midnight(DAY)}]
        with patch.object(api,"select_bindings",return_value={}),patch.object(api,"read_records") as read:
            with self.assertRaises(ValueError):
                api.load_period(lambda:db,devices(),DAY,"month",None)
            read.assert_not_called()
        db.rollback.assert_called_once()
        db.close.assert_called_once()

if __name__=="__main__":
    unittest.main()
