"""Exact stored timestamp diagnostics; chart decimation never defines coverage."""
from datetime import datetime,timedelta
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock,patch
from werkzeug.exceptions import HTTPException
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import app as a, archive_modbus_blueprint as archive_modbus_routes
T=datetime(2026,12,11,10)
def p(seconds,v=0,q="good",microseconds=0):
    return {"observed_at_utc":T+timedelta(seconds=seconds,microseconds=microseconds),"value_decimal":v,"quality":q}
class Coverage(unittest.TestCase):
    def test_exact_threshold_and_edge_intervals(self):
        r=a.archive_series_coverage([p(10,Decimal("0")),p(130,None,"bad"),p(250,Decimal("3"),microseconds=1),p(260,"NaN","bad")],T,T+timedelta(seconds=300),120)
        self.assertEqual(r["record_count"],4)
        self.assertEqual(r["finite_count"],2)
        self.assertEqual(r["quality_counts"],{"good":2,"bad":2})
        self.assertEqual(r["interior_gap_count"],1)
        self.assertEqual(r["longest_interior_gap_us"],120000001)
        self.assertEqual(r["largest_gaps"][0]["after_utc"],T+timedelta(seconds=130))
        self.assertEqual(r["leading_unobserved_us"],10000000)
        self.assertEqual(r["trailing_unobserved_us"],40000000)
        self.assertIsNone(r["expected_poll_count"])
        self.assertFalse(r["physical_verified"])
    def test_empty_and_order_guard(self):
        r=a.archive_series_coverage([],T,T+timedelta(hours=1),120)
        self.assertIsNone(r["first_at"])
        self.assertIsNone(r["leading_unobserved_us"])
        for points in ([p(1),p(1)],[p(2),p(1)],[p(-1)],[p(3601)]):
            with self.assertRaises(ValueError):a.archive_series_coverage(points,T,T+timedelta(hours=1),120)
    def test_largest_gaps_bounded(self):
        r=a.archive_series_coverage([p(i*121) for i in range(31)],T,T+timedelta(hours=2),120)
        self.assertEqual(r["interior_gap_count"],30)
        self.assertEqual(len(r["largest_gaps"]),20)
        self.assertEqual(r["interior_gap_duration_us"],30*121000000)
    def test_route_raw_read_and_guard(self):
        path="/api/v1/archive/series-coverage?key=pv_power&device=deye_inverter_1&start=2026-12-11T10:00:00Z&end=2026-12-11T11:00:00Z"
        db=MagicMock()
        with a.app.test_request_context(path),patch.object(a,"conn",return_value=db),patch.object(a,"selected_overview_device_id",return_value=7),patch.object(a,"rows",return_value=[p(0),p(121)]) as read:
            r=archive_modbus_routes.archive_series_coverage_route().get_json()
            self.assertEqual(r["source"],"stored_signal_samples")
            self.assertEqual(r["interior_gap_count"],1)
            sql,params=read.call_args.args
            self.assertIn("rakurs_samples",sql)
            self.assertEqual(params[-1],a.ARCHIVE_COVERAGE_MAX_ROWS+1)
            db.rollback.assert_called_once()
        with a.app.test_request_context(path+"&gap_seconds=42"):
            with self.assertRaises(HTTPException) as e:archive_modbus_routes.archive_series_coverage_route()
            self.assertEqual(e.exception.code,400)
    def test_field_alias_preserves_current_binding_scope(self):
        path="/api/v1/archive/series-coverage?key=bms_temperature&start=2026-12-11T10:00:00Z&end=2026-12-11T11:00:00Z"
        with a.app.test_request_context(path),patch.object(a,"conn",return_value=MagicMock()),patch.object(a,"field_history_device",return_value={"id":1}),patch.object(a,"field_history_payload",return_value={"points":[p(0,1),p(121,2)],"truncated":False}) as read:
            r=archive_modbus_routes.archive_series_coverage_route().get_json()
            self.assertEqual(r["source"],"current_binding_filtered_fields")
            self.assertEqual(r["interior_gap_count"],1)
            self.assertEqual(read.call_args.kwargs["page_size"],a.ARCHIVE_COVERAGE_MAX_ROWS)
if __name__=="__main__":unittest.main()
