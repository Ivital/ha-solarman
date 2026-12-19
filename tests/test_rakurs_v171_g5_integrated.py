"""V171 integrated regression: cursor, cache and exact CSV revision."""
import unittest
from datetime import datetime,timedelta,date
from decimal import Decimal as D
from unittest.mock import patch
from pathlib import Path
import sys,json,copy
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import app as web,site_history as h,site_rollup as roll,site_rollup_store as store,site_history_materialized as m, weather_pv_blueprint as weather_pv_routes, parallel_blueprint as parallel_routes
T=datetime(2026,12,10)
SIG="a"*64
def sample():
    lo=roll.utc_midnight(date(2026,12,10));hi=lo+timedelta(minutes=30)
    keys=[(i,k) for i in (1,2) for k in ("pv","load","battery","grid")]+[(1,"generator"),(1,"external_ct")]
    streams={k:[(lo+timedelta(seconds=i),D(1)) for i in range(-120,1921,30)] for k in keys}
    return dict(h.build(streams,lo,hi),source_signature=SIG,source_cutoff_utc=hi+timedelta(minutes=3))
class G5Tests(unittest.TestCase):
    def test_cursor_not_ignored_by_auto(self):
        with web.app.test_request_context("/api/v1/history/range",query_string={"key":"load_power","start":T.isoformat()+"Z","end":(T+timedelta(hours=1)).isoformat()+"Z","before":(T+timedelta(minutes=30)).isoformat()+"Z","resolution":"auto"}):
            with patch.object(web,"selected_overview_device_id",return_value=2),patch.object(web,"chart_payload") as chart,patch.object(web,"rows",return_value=[]) as rows:
                r=weather_pv_routes.history_range().get_json()
                chart.assert_not_called()
                self.assertIn("m.observed_at_utc < %s",rows.call_args.args[0])
                self.assertEqual(r["primary_device_id"],2)
    def test_revision_changes_with_values_or_gaps_not_read_time(self):
        r=sample();a=h.data_revision(r)
        other=copy.deepcopy(r)
        other["source_cutoff_utc"]+=timedelta(seconds=1)
        other["scenarios"][h.SCOPES[0]]["buckets"][0]["history_origin"]="materialized"
        self.assertEqual(h.data_revision(other),a)
        other["scenarios"][h.SCOPES[0]]["buckets"][0]["channels"]["pv"]["mean_kw"]=None
        self.assertNotEqual(h.data_revision(other),a)
    def test_csv_revision_guard(self):
        r=sample();rev=h.data_revision(r)
        q={"start":h.stamp(r["start"]),"end":h.stamp(r["end"]),"format":"csv"}
        for expected,status in ((rev,200),("b"*64,409)):
            with web.app.test_request_context("/api/v1/parallel/site-history",query_string={**q,"data_revision":expected}):
                with patch.object(web,"parallel_registered_devices",return_value=[]),patch.object(h,"load",return_value=r):
                    response=parallel_routes.parallel_site_history()
                    if status==200:self.assertEqual(response.headers["X-RAKURS-Data-Revision"],rev)
                    else:self.assertEqual(response[1],409)
    def test_decode_once_and_replay_dirty_never_reused(self):
        r=sample();day=date(2026,12,10);row=roll.record(day,r)
        raw=dict(local_day=day,snapshot_utc=r["source_cutoff_utc"],window_start_utc=r["start"],window_end_utc=r["end"],source_signature=SIG,report_json=store.canonical(row),replay_dirty=False)
        with patch.object(m,"decode",wraps=m.decode) as decode:
            decoded={}
            rows,dirty=store.read_records(lambda *a:[raw],day,day+timedelta(days=1),r["source_cutoff_utc"],SIG,include_history=True,decoded_history=decoded)
            self.assertEqual(len(m.materialized(rows,r["start"],r["end"],r["source_cutoff_utc"],decoded_history=decoded)),6)
            self.assertEqual(decode.call_count,1)
            raw["replay_dirty"]=True;decoded={}
            rows,dirty=store.read_records(lambda *a:[raw],day,day+timedelta(days=1),r["source_cutoff_utc"],SIG,include_history=True,decoded_history=decoded)
            self.assertEqual(rows,[])
            self.assertEqual(decoded,{})
            self.assertEqual(dirty,[day.isoformat()])
    def test_corrupt_cache(self):
        from standalone import history_cache as c
        from test_rakurs_v103_history_cache import Cache as CacheFixture,T as CACHE_T
        fixture=CacheFixture()
        fixture.setUp()
        try:
            lo=CACHE_T-timedelta(hours=23);tick=c.m.tick(lo)
            original=fixture.db.execute("SELECT payload FROM cache_bucket WHERE tick=?",(tick,)).fetchone()[0]
            row=json.loads(original);row["covered_seconds"]="301"
            with fixture.db:fixture.db.execute("UPDATE cache_bucket SET payload=? WHERE tick=?",(json.dumps(row),tick))
            self.assertIsNone(c.cached_report(fixture.path,fixture.loader,lo,CACHE_T,CACHE_T))
        finally:fixture.doCleanups()
if __name__=="__main__":unittest.main()
