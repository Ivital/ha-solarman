from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone.common_power_history import build_history
from standalone.energy_common_window import KEYS,estimate_window
from standalone import app as web, weather_pv_blueprint as weather_pv_routes

T=datetime(2026,12,6,12)

def at(s):
    return T+timedelta(seconds=s)

def streams(times=range(0,601,60)):
    vals={"pv":D(2),"load":D(3),"battery":D(-1),"grid":D(2)}
    return {k:[(at(t),vals[k[1]]) for t in times] for k in KEYS}


class CommonHistoryTests(unittest.TestCase):
    def test_aligned_cache_identity_tracks_approved_revisions(self):
        from standalone.common_power_history import aligned_source_signature
        from standalone.verified_decode import rule_revision
        serial="2603200763"
        identity={str(3+i):int.from_bytes(serial[2*i:2*i+2].encode(),"big") for i in range(5)}
        identity["18"]=49248
        variant={**identity,"18":49250}
        rule={"word_offsets":[0],"encoding":"u16","scale":"1"}
        binding=dict(field_key="p3_0155",signal_id=1,source_serial=serial,
                     function_code=3,start_address=588,word_count=1,rule_json=rule,
                     identity_words_json=identity,identity_variants_json=None)
        binding["mapping_revision"]=rule_revision(rule,identity,serial,3,588,1)
        approved={**binding,"identity_variants_json":[dict(
            base_revision=binding["mapping_revision"],
            mapping_revision=rule_revision(rule,variant,serial,3,588,1),identity=variant)]}
        old=aligned_source_signature("base",{(1,"pv"):binding},{1:binding},binding)
        for selected,soc,gen in (({(1,"pv"):approved},{1:binding},binding),
                                  ({(1,"pv"):binding},{1:approved},binding),
                                  ({(1,"pv"):binding},{1:binding},approved)):
            self.assertNotEqual(old,aligned_source_signature("base",selected,soc,gen))
        self.assertEqual(old,aligned_source_signature("base",{(1,"pv"):binding},{1:binding},binding))

    def test_full_buckets_signed_sum(self):
        s=streams()
        r=build_history(s,T,at(600))
        self.assertEqual(r["covered_seconds"],600)
        self.assertEqual(len(r["buckets"]),2)
        for b in r["buckets"]:
            self.assertEqual(b["state"],"full")
            for ch,expected in (("pv",4),("load",6),("battery",-2),("grid",4)):
                self.assertAlmostEqual(b["channels"][ch]["mean_kw"],D(expected))
        self.assertFalse(r["aggregation_verified"])

    def test_gap_and_partial_mean_not_zero(self):
        s=streams()
        s[2,"grid"]=[p for p in s[2,"grid"] if p[0] not in (at(120),at(180))]
        r=build_history(s,T,at(600))
        self.assertEqual(r["buckets"][0]["state"],"partial")
        self.assertEqual(r["buckets"][0]["covered_seconds"],120)
        self.assertIsNone(r["buckets"][0]["channels"]["pv"]["mean_kw"])
        self.assertIsNotNone(r["buckets"][0]["channels"]["pv"]["positive_kwh"])
        self.assertEqual(r["buckets"][1]["state"],"full")
        s[2,"grid"]=[]
        r=build_history(s,T,at(600))
        self.assertEqual(r["state"],"unavailable")
        for b in r["buckets"]:
            self.assertEqual(b["state"],"missing")
            self.assertIsNone(b["channels"]["pv"]["positive_kwh"])

    def test_cancellation_and_integral_equivalence(self):
        s=streams()
        s[1,"battery"]=[(at(t),D(3)-D(t)/100) for t in range(0,601,60)]
        s[2,"battery"]=[(at(t),D(-1)) for t in range(0,601,60)]
        s[2,"load"]=[p for p in s[2,"load"] if p[0] not in (at(120),at(180))]
        lo,hi=at(15),at(570)
        r=build_history(s,lo,hi)
        e=estimate_window(s,lo,hi)
        self.assertEqual(r["covered_seconds"],e["covered_seconds"])
        for ch in ("pv","load","grid","battery"):
            for direction in ("positive_kwh","negative_kwh"):
                total=sum((b["channels"][ch][direction] or D(0) for b in r["buckets"]),D(0))
                self.assertAlmostEqual(total,e["net"][ch][direction],places=20)

    def test_utc_grid_clipped_edges_and_legacy_relative_grid(self):
        s=streams()
        soc={did:[(at(t),D(71)) for t in range(0,601,60)] for did in (1,2)}
        lo,hi=at(3),at(597)
        r=build_history(s,lo,hi,soc_streams=soc,utc_grid=True)
        self.assertEqual(r["history_grid"],"utc5_clipped_v1")
        self.assertEqual([(b["start"],b["end"]) for b in r["buckets"]],
                         [(lo,at(300)),(at(300),hi)])
        self.assertEqual(r["covered_seconds"],594)
        for b in r["buckets"]:
            self.assertEqual(b["state"],"full")
            self.assertEqual(b["aligned_values"]["soc"],D(71))
            self.assertEqual(b["aligned_values"]["pv1"],D(2))
        legacy=build_history(s,lo,hi,soc_streams=soc)
        self.assertNotIn("history_grid",legacy)
        self.assertEqual(legacy["buckets"][0]["end"],at(303))
        # Explicit gaps remain missing, not zero, after grid clipping.
        s[2,"grid"]=[]
        gap=build_history(s,lo,hi,soc_streams=soc,utc_grid=True)
        self.assertTrue(all(b["channels"]["grid"]["mean_kw"] is None for b in gap["buckets"]))
        self.assertTrue(all(b["aligned_values"]["soc"]==D(71) for b in gap["buckets"]))

    def test_signed_branch_means_and_cache_roundtrip(self):
        import json
        from standalone.history_materialized import checked_rows, CHANNELS
        from standalone.history_cache import restored_bucket
        s=streams()
        values={(1,"load"):D("2.4"),(2,"load"):D("3.6"),(1,"battery"):D("-1.5"),(2,"battery"):D("0.5"),(1,"grid"):D("3"),(2,"grid"):D("-3")}
        for k,v in values.items():
            s[k]=[(t,v) for t,_ in s[k]]
        r=build_history(s,T,at(600),soc_streams={})
        r.update(source_signature="a"*64,aligned_axis="interval_midpoint_utc_v1",aligned_channels=list(CHANNELS))
        self.assertEqual(r["branch_history"],"common_signed_mean_v1")
        for b in r["buckets"]:
            for (did,ch),v in values.items():
                self.assertEqual(b["branch_values"][ch+str(did)],v)
            for ch in ("load","battery","grid"):
                self.assertAlmostEqual(b["branch_values"][ch+"1"]+b["branch_values"][ch+"2"],b["channels"][ch]["mean_kw"])
        self.assertEqual(r["buckets"][0]["channels"]["grid"]["mean_kw"],0)
        _,rows=checked_rows(r,T,at(600))
        self.assertEqual(restored_bucket(json.loads(rows[0][1])),r["buckets"][0])
        r["buckets"][0]["branch_values"]["grid1"]=D(4)
        with self.assertRaises(ValueError):
            checked_rows(r,T,at(600))
        s[2,"grid"]=[]
        gap=build_history(s,T,at(600),soc_streams={})
        self.assertTrue(all(v is None for b in gap["buckets"] for v in b["branch_values"].values()))

    def test_utc_grid_direct_api_fallback(self):
        import os
        url="/api/v1/history/range?net=1&method=aligned-v1&grid=utc5&key=load_power&start=2026-12-06T12:00:03Z&end=2026-12-06T12:09:57Z"
        report={"state":"estimated","history_grid":"utc5_clipped_v1","buckets":[]}
        for cache_file in ("","/tmp/test-rakurs-cache.sqlite"):
            with self.subTest(cache=bool(cache_file)), web.app.test_request_context(url),patch.dict(os.environ,{"RAKURS_HISTORY_CACHE_FILE":cache_file}),patch.object(web,"parallel_registered_devices",return_value=[]),patch.object(web,"one",return_value={"utc":at(600)}),patch("standalone.history_cache.cached_report",return_value=None),patch("standalone.common_power_history.load_history",return_value=report) as load:
                r=weather_pv_routes.history_range().get_json()
                self.assertEqual(r["history_grid"],"utc5_clipped_v1")
                load.assert_called_once_with(web.open_db,[],at(3),at(597),aligned=True,utc_grid=True)

    def test_minute_grid_limits_the_blank_span_of_a_short_outage(self):
        s=streams(range(0,1201,10))
        # 170 s without grid samples on one stream, straddling the 5-minute edge.
        s[2,"grid"]=[p for p in s[2,"grid"] if not 250<(p[0]-T).total_seconds()<420]
        soc={did:[(at(t),D(71)) for t in range(0,1201,10)] for did in (1,2)}
        five=build_history(s,at(0),at(1200),soc_streams=soc,utc_grid=True)
        minute=build_history(s,at(0),at(1200),soc_streams=soc,utc_grid=True,bucket_seconds=60)
        self.assertEqual((five["bucket_seconds"],five["history_grid"]),(300,"utc5_clipped_v1"))
        self.assertEqual((minute["bucket_seconds"],minute["history_grid"]),(60,"utc1_clipped_v1"))
        self.assertEqual(len(five["buckets"]),4)
        self.assertEqual(len(minute["buckets"]),20)
        self.assertEqual(minute["covered_seconds"],five["covered_seconds"])
        blank=lambda r:sum(b["expected_seconds"] for b in r["buckets"] if b["state"]!="full")
        self.assertEqual((blank(five),blank(minute)),(600,180))
        for b in minute["buckets"]:
            self.assertEqual(b["expected_seconds"],60)
            if b["state"]!="full":
                # Missing intervals never become zero on the finer grid either.
                self.assertIsNone(b["channels"]["grid"]["mean_kw"])
                self.assertIsNone(b["aligned_values"]["pv1"])
            else:
                self.assertEqual(b["aligned_values"]["soc"],D(71))

    def test_minute_grid_requires_an_aligned_utc_grid(self):
        from standalone.common_power_history import load_history
        s=streams()
        with self.assertRaises(ValueError):
            build_history(s,T,at(600),bucket_seconds=60)
        with self.assertRaises(ValueError):
            build_history(s,T,at(600),utc_grid=True,bucket_seconds=120)
        for kwargs in (dict(aligned=True,bucket_seconds=60),dict(utc_grid=True,bucket_seconds=60),
                       dict(aligned=True,utc_grid=True,bucket_seconds=120)):
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):
                load_history(None,[],T,at(600),**kwargs)

    def test_minute_grid_endpoint_is_live_aligned_and_bounded(self):
        import os
        from werkzeug.exceptions import BadRequest
        base="/api/v1/history/range?net=1&method=aligned-v1&grid=utc1&key=load_power&start=2026-12-06T12:00:03Z&end="
        report={"state":"estimated","history_grid":"utc1_clipped_v1","bucket_seconds":60,"buckets":[]}
        with web.app.test_request_context(base+"2026-12-06T12:09:57Z"),patch.dict(os.environ,{"RAKURS_HISTORY_CACHE_FILE":"/tmp/test-rakurs-cache.sqlite"}),patch.object(web,"parallel_registered_devices",return_value=[]),patch("standalone.history_cache.cached_report",return_value=None) as cached,patch("standalone.common_power_history.load_history",return_value=report) as load:
            r=weather_pv_routes.history_range().get_json()
            self.assertEqual((r["history_grid"],r["bucket_seconds"]),("utc1_clipped_v1",60))
            load.assert_called_once_with(web.open_db,[],at(3),at(597),aligned=True,utc_grid=True,bucket_seconds=60)
            cached.assert_not_called()
        # Over 24 h, or not the aligned method: rejected before any archive read.
        urls=(base+"2026-12-07T12:00:04Z",
              "/api/v1/history/range?net=1&grid=utc1&key=load_power&start=2026-12-06T12:00:03Z&end=2026-12-06T12:09:57Z")
        for url in urls:
            with self.subTest(url=url),web.app.test_request_context(url),patch("standalone.common_power_history.load_history") as load:
                with self.assertRaises(BadRequest):
                    weather_pv_routes.history_range()
                load.assert_not_called()

    def test_invalid_window_or_duplicate(self):
        s=streams()
        with self.assertRaises(ValueError):
            build_history(s,T,T+timedelta(hours=26))
        s[1,"pv"].insert(1,s[1,"pv"][0])
        with self.assertRaises(ValueError):
            build_history(s,T,at(600))
        del s[2,"grid"]
        with self.assertRaises(ValueError):
            build_history(s,T,at(600))

    def test_no_extrapolation_at_edges(self):
        s=streams(range(60,541,60))
        r=build_history(s,T,at(600))
        self.assertEqual(r["covered_seconds"],480)
        self.assertTrue(all(b["state"]=="partial" for b in r["buckets"]))

    def test_opt_in_dispatch_and_no_local_fallback(self):
        url="/api/v1/history/range?net=1&key=battery_power&start=2026-12-06T12:00:00Z&end=2026-12-06T12:10:00Z"
        with web.app.test_request_context(url),patch.object(web,"parallel_registered_devices",return_value=[]),patch("standalone.common_power_history.load_history",side_effect=ValueError("no pair")),patch.object(web,"selected_overview_device_id") as local:
            r=weather_pv_routes.history_range().get_json()
            self.assertEqual(r["state"],"unavailable")
            self.assertEqual(r["buckets"],[])
            local.assert_not_called()

if __name__=="__main__":
    unittest.main()
