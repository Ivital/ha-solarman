"""Engineering export: bounded pages, exact UTC, archived evidence and fail-closed completion."""
from datetime import datetime,timedelta
from decimal import Decimal
from pathlib import Path
import csv
import io
import json
import sys
import unittest
from unittest.mock import MagicMock,patch
from werkzeug.exceptions import HTTPException

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import app as a, archive_modbus_blueprint as archive_modbus_routes

T=datetime(2026,12,11,10,0,0,123456)
DEVICE={"id":1,"slot_no":1,"device_key":"deye_inverter_1","kind":"inverter",
        "member_verified":1,"transport_verified":1}
PROOF={"field_id":21,"frame_id":31,"poll_id":41,"mapping_revision":"a"*64}

def point(at,value,**extra):
    return dict(observed_at_utc=at,value_decimal=value,unit="kW",quality="good",
        ingest_source="rakurs_verified_decoder",archive_evidence_state="recorded",
        archive_reference=json.dumps(PROOF),raw_value="=1+1") | extra

def records(stream):
    return list(csv.DictReader(io.StringIO("".join(stream).lstrip("\ufeff"))))

class EngineeringExportTests(unittest.TestCase):
    def test_exact_two_pages_and_reference(self):
        times=[T+timedelta(microseconds=i) for i in range(3)]
        points=[point(times[0],Decimal("-0.000000000001")),
                point(times[1],Decimal("0")),point(times[2],Decimal("1.123456789012"))]
        page=MagicMock(side_effect=[
            {"points":points[1:],"truncated":True,"next_before":a.serialize(times[1])},
            {"points":points[:1],"truncated":False}])
        with patch.object(a,"ENGINEERING_EXPORT_PAGE",2):
            data=records(a.engineering_csv_stream([(DEVICE,"pv_power",3)],3,page))
        self.assertEqual([r["observed_at_utc"] for r in data[:-1]],
                         [a.serialize(t) for t in reversed(times)])
        self.assertEqual([r["value_decimal"] for r in data[:-1]],
                         ["1.123456789012","0","-1E-12"])
        self.assertEqual(json.loads(data[0]["archive_reference"]),PROOF)
        self.assertEqual(data[0]["raw_value"],"'=1+1")
        self.assertEqual(page.call_args_list[1].args,(DEVICE,"pv_power",times[1]))
        self.assertEqual([data[-1][k] for k in ("record_type","export_state","expected_records","written_records")],
                         ["export_end","complete","3","3"])

    def test_incomplete_never_looks_complete(self):
        bad=[{"points":[point(T,1,archive_reference=None)],"truncated":False},
             {"points":[point(T,1),point(T,2)],"truncated":False},
             {"points":[point(T,1)],"truncated":True,"next_before":a.serialize(T+timedelta(seconds=1))},
             {"points":[],"truncated":False}]
        for result in bad:
            with self.subTest(result=result):
                data=records(a.engineering_csv_stream([(DEVICE,"pv_power",2)],2,lambda *_:result))
                self.assertEqual(data[-1]["export_state"],"incomplete")
                self.assertEqual(data[-1]["written_records"],"0")
        data=records(a.engineering_csv_stream([(DEVICE,"pv_power",1)],1,lambda *_:None,clock=lambda:10,deadline=9))
        self.assertEqual(data[-1]["export_state"],"incomplete")

    def test_missing_and_field_source(self):
        for key,p in (("pv_power",point(T,None,archive_evidence_state="legacy_or_other",archive_reference=None)),
                      ("bms_temperature",point(T,Decimal("25.1"),mapping_revision=PROOF["mapping_revision"]))):
            data=records(a.engineering_csv_stream([(DEVICE,key,1)],1,lambda *_:{"points":[p]}))
            self.assertEqual(data[-1]["export_state"],"complete")
            if key=="pv_power":
                self.assertEqual(data[0]["value_decimal"],"")
                self.assertEqual(data[0]["archive_reference"],"")
            else:
                self.assertEqual(data[0]["archive_evidence_state"],"current_binding_filtered")
                self.assertEqual(data[0]["field_key"],a.FIELD_HISTORY_KEYS[key])

    url="/api/v1/archive/engineering.csv?start=2026-12-11T10:00:00Z&end=2026-12-11T11:00:00Z&s=deye_inverter_1/pv_power"

    def mock_db(self,count=1):
        db=MagicMock()
        db.open=True
        db.close.side_effect=lambda:setattr(db,"open",False)
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.side_effect=[{"id":7},{"n":count}]
        cur.fetchall.return_value=[point(T,Decimal("0"))]
        return db,cur

    def test_route_uses_read_only_snapshot_and_retained_proof(self):
        db,cur=self.mock_db()
        auth_db=MagicMock()
        with patch.object(a,"open_db",return_value=db),\
            patch.object(a,"parallel_registered_devices",return_value=[DEVICE]):
            with a.app.test_request_context(self.url):
                a.g.mysql=auth_db
                response=archive_modbus_routes.engineering_archive_export()
                self.assertTrue(response.is_streamed)
                self.assertEqual(response.headers["X-Accel-Buffering"],"no")
            # Real WSGI lifecycle: request teardown has already occurred.
            auth_db.close.assert_called_once()
            self.assertTrue(db.open)
            self.assertTrue(a._ENGINEERING_EXPORT_LOCK.locked())
            data=records([response.get_data(as_text=True)])
            response.close()
            self.assertEqual(data[-1]["export_state"],"complete")
            sql,params=cur.execute.call_args.args
            self.assertIn("archive_reference",sql)
            self.assertIn("ix_decoder_evidence_signal",sql)
            self.assertIn("m.observed_at_utc BETWEEN %s AND %s",sql)
            self.assertEqual(params[-1],a.ENGINEERING_EXPORT_PAGE+1)
            self.assertEqual([c.args[0] for c in cur.execute.call_args_list[:2]],[
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ",
                "START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY"])
            db.rollback.assert_called_once()
            db.close.assert_called_once()
        self.assertFalse(a._ENGINEERING_EXPORT_LOCK.locked())

    def test_rollback_interface_error_does_not_truncate_completed_csv(self):
        db,cur=self.mock_db()
        db.rollback.side_effect=a.pymysql.err.InterfaceError(0,"")
        with patch.object(a,"open_db",return_value=db),\
            patch.object(a,"parallel_registered_devices",return_value=[DEVICE]):
            with a.app.test_request_context(self.url):
                response=archive_modbus_routes.engineering_archive_export()
            with self.assertLogs(a.LOGGER,level="WARNING"):
                data=records([response.get_data(as_text=True)])
            response.close()
        self.assertEqual(data[-1]["export_state"],"complete")
        self.assertEqual(data[-1]["written_records"],"1")
        db.close.assert_called_once()
        self.assertFalse(a._ENGINEERING_EXPORT_LOCK.locked())

    def test_disconnect_before_or_during_iteration_releases_snapshot(self):
        for started in (False,True):
            with self.subTest(started=started):
                db,cur=self.mock_db()
                with patch.object(a,"open_db",return_value=db),\
                    patch.object(a,"parallel_registered_devices",return_value=[DEVICE]):
                    with a.app.test_request_context(self.url):
                        response=archive_modbus_routes.engineering_archive_export()
                    if started:
                        next(iter(response.response))
                    response.close()
                    response.close()
                db.rollback.assert_called_once()
                db.close.assert_called_once()
                self.assertFalse(a._ENGINEERING_EXPORT_LOCK.locked())

    def test_failed_read_after_header_has_incomplete_footer(self):
        db,cur=self.mock_db()
        cur.fetchall.side_effect=a.pymysql.err.InterfaceError(0,"")
        with patch.object(a,"open_db",return_value=db),\
            patch.object(a,"parallel_registered_devices",return_value=[DEVICE]):
            with a.app.test_request_context(self.url):
                response=archive_modbus_routes.engineering_archive_export()
            data=records([response.get_data(as_text=True)])
            response.close()
        self.assertEqual(data[-1]["export_state"],"incomplete")
        self.assertEqual(data[-1]["written_records"],"0")
        db.close.assert_called_once()
        self.assertFalse(a._ENGINEERING_EXPORT_LOCK.locked())

    def test_reject_duplicate_series_and_over_budget(self):
        with a.app.test_request_context(self.url+"&s=deye_inverter_1/pv_power"):
            with self.assertRaises(HTTPException) as e:archive_modbus_routes.engineering_archive_export()
            self.assertEqual(e.exception.code,400)
        db,cur=self.mock_db(a.ENGINEERING_EXPORT_LIMIT+1)
        with a.app.test_request_context(self.url),patch.object(a,"open_db",return_value=db),\
            patch.object(a,"parallel_registered_devices",return_value=[DEVICE]):
            with self.assertRaises(HTTPException) as e:archive_modbus_routes.engineering_archive_export()
            self.assertEqual(e.exception.code,413)
        db.close.assert_called_once()
        self.assertFalse(a._ENGINEERING_EXPORT_LOCK.locked())


if __name__=="__main__":
    unittest.main()
