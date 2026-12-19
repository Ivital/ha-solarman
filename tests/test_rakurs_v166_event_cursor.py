"""Read-only keyset event journal contract and bounded state-history reads."""
from datetime import datetime, timedelta
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from werkzeug.exceptions import BadRequest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import app as web, weather_pv_blueprint as weather_pv_routes, alerts_events_blueprint as alerts_events_routes


class EventCursorTests(unittest.TestCase):
    def test_keyset_literal_search_ties_and_snapshot(self):
        stamp=datetime(2026,12,12,12,0,0,123456)
        anchor=9007199254741000
        source=[dict(id=anchor-i, observed_at_utc=stamp, severity="warning",
                     event_code="TEST",message="literal %_!",device_key="deye_inverter_1")
                for i in range(3)]
        with patch.object(web,"one",return_value={"id":anchor}) as high, \
             patch.object(web,"rows",return_value=source) as query:
            with web.app.test_request_context("/api/v1/events?method=keyset-v1&limit=2&q=%25_%21"):
                first=alerts_events_routes.events().get_json()
            sql,args=query.call_args.args
            self.assertIn("LIKE %s ESCAPE '!'",sql)
            self.assertEqual(args[:2],("%!%!_!!%","%!%!_!!%"))
            self.assertEqual(args[-2:],(anchor,3))
            self.assertNotIn("OFFSET",sql)
            self.assertEqual(first["snapshot"],str(anchor))
            self.assertEqual([e["id"] for e in first["events"]],[str(anchor),str(anchor-1)])
            self.assertEqual(first["next_cursor"],dict(before_at="2026-12-12T12:00:00.123456Z",before_id=str(anchor-1)))
            query.return_value=source[2:]
            with web.app.test_request_context("/api/v1/events",query_string={
                    "method":"keyset-v1","limit":2,"snapshot":first["snapshot"],**first["next_cursor"]}):
                second=alerts_events_routes.events().get_json()
            sql,args=query.call_args.args
            self.assertIn("e.observed_at_utc = %s AND e.id < %s",sql)
            self.assertEqual(args,(anchor,stamp,stamp,anchor-1,3))
            self.assertEqual([e["id"] for e in second["events"]],[str(anchor-2)])
            self.assertFalse(second["has_more"])
            self.assertIsNone(second["next_cursor"])
            high.assert_called_once()

    def test_bad_cursor_and_search_rejected_without_reads(self):
        for args in ("offset=1","before_id=2","snapshot=1&before_id=2&before_at=2026-12-12T12:00:00Z",
                     "snapshot=18446744073709551616","snapshot=-1","q="+("x"*121)):
            with self.subTest(args=args),patch.object(web,"one") as one,patch.object(web,"rows") as rows:
                with web.app.test_request_context("/api/v1/events?method=keyset-v1&"+args):
                    with self.assertRaises(BadRequest):
                        alerts_events_routes.events()
                one.assert_not_called()
                rows.assert_not_called()

    def test_seven_day_raw_page_size_and_legacy(self):
        start="2026-12-05T00:00:00Z"
        end="2026-12-12T00:00:00.000999Z"
        with patch.object(web,"selected_overview_device_id",return_value=1),patch.object(web,"rows",return_value=[]) as query:
            for purpose,limit in (("state-timeline-v1",5001),("",1001)):
                with web.app.test_request_context("/api/v1/history/range",query_string={
                    "key":"battery_soc","device":"deye_inverter_1","start":start,"end":end,"purpose":purpose}):
                    result=weather_pv_routes.history_range().get_json()
                self.assertEqual(result["points"],[])
                self.assertEqual(query.call_args.args[1][-1],limit)
            with web.app.test_request_context("/api/v1/history/range",query_string={
                "key":"battery_soc","start":"2026-12-04T00:00:00Z","end":end,"purpose":"state-timeline-v1"}):
                with self.assertRaises(BadRequest):
                    weather_pv_routes.history_range()


if __name__=="__main__":
    unittest.main()
