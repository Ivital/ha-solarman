"""V88.3: coverage labels count physical evidence, not catalog or legacy flags."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone import app as m

class CoverageTests(unittest.TestCase):
    def test_coverage_partitions_and_binding_counts(self):
        def row(active=0,verified=0,value=None,text=None,age=None):
            return dict(binding_active=active,physical_verified=verified,
                        value_decimal=value,value_text=text,age_seconds=age)
        data=[row(1,1,0,age=120),row(1,1,text="0000",age=121),
              row(1,0,42,age=1),row(1,0),row(0,0,0,age=1),row()]
        self.assertEqual(m.modbus_coverage(data),dict(catalog=6,active=4,
            verified=2,fresh=1,archived=1,unverified=2,missing=2,active_without_evidence=2))
        self.assertEqual([r["coverage_state"] for r in data],
            ["fresh","archived","unverified","missing","unverified","missing"])
    def test_future_timestamp_never_fresh(self):
        row=dict(binding_active=1,physical_verified=1,value_decimal=1,age_seconds=-1)
        self.assertEqual(m.modbus_coverage([row])["fresh"],0)
    def test_indexed_exact_lookup_and_identity(self):
        with patch.object(m,"rows",return_value=[]) as q:
            self.assertEqual(m.latest_modbus_fields(2),[])
        sql,params=q.call_args.args
        self.assertEqual(params,(2,2))
        self.assertIn("MAX(observed_at_utc) AS latest_at",sql)
        self.assertIn("WHERE device_id=%s GROUP BY device_id,field_id",sql)
        self.assertIn("m.device_id=newest.device_id",sql)
        self.assertIn("m.field_id=newest.field_id AND m.observed_at_utc=newest.latest_at",sql)
        self.assertIn("e.mapping_revision=b.mapping_revision",sql)
        self.assertIn("d.serial_number=b.serial_number",sql)
        self.assertIn("p.member_verified=1",sql)
        self.assertIn("p.transport_verified=1",sql)
        self.assertIn("m.ingest_source='rakurs_verified_decoder'",sql)
        self.assertNotIn("GROUP BY field_id",sql)

if __name__=="__main__":unittest.main()
