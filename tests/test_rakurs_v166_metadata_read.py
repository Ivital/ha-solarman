"""Regression for bounded metadata read shape and unchanged projections."""
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import app as m


class MetadataReadTests(unittest.TestCase):
    def test_explicit_primary_key_branches_and_existing_evidence(self):
        stamp=datetime(2026,12,14)
        catalog=[dict(id=7,field_key="p3_0002"),dict(id=8,field_key="p3_0146")]
        common=dict(quality="good",observed_at_utc=stamp,ingest_source="rakurs_verified_decoder",
                    transport_unit_id=1,field_unit=None,binding_signal_id=None,evidence_signal_id=None,value_text=None)
        records=[dict(common,field_key="p3_0002",value_decimal=Decimal(1)),
                 dict(common,field_key="p3_0146",value_decimal=Decimal(2))]
        with patch.object(m,"rows",side_effect=[catalog,records]) as query:
            got=m.physical_metadata_reports(1,["inverter_address","inverter_status"])
        self.assertEqual(query.call_count,2)
        sql,args=query.call_args_list[1].args
        self.assertEqual(args,(1,7,1,8,"p3_0002","p3_0146"))
        self.assertEqual(sql.count("WHERE x.device_id=%s AND x.field_id=%s"),2)
        self.assertEqual(sql.count("ORDER BY x.observed_at_utc DESC LIMIT 1"),2)
        self.assertIn("UNION ALL",sql)
        for predicate in ("e.mapping_revision=b.mapping_revision","e.signal_id <=> b.signal_id",
            "rf.captured_at_utc=e.observed_at_utc","rp.slave_id=p.modbus_address",
            "fp.poll_id=rp.id","p.member_verified=1","p.transport_verified=1",
            "rf.captured_at_utc<=UTC_TIMESTAMP(6)","rp.exception_count=0"):
            self.assertIn(predicate,sql)
        self.assertEqual(got["inverter_address"]["raw_value"],"Unit ID 1 · регістр 1: 1")
        self.assertEqual(got["inverter_status"]["raw_value"],"Код: 2")

    def test_master_only_and_absent_catalog(self):
        with patch.object(m,"rows",return_value=[]) as query:
            self.assertEqual(m.physical_metadata_reports(2,["battery_alarm","battery_fault","bms_current"]),{})
            query.assert_not_called()
            self.assertEqual(m.physical_metadata_reports(1,["battery_alarm"]),{})
            query.assert_called_once()


if __name__=="__main__":
    unittest.main()
