import json
from datetime import datetime,timedelta
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.app import app, serialize, compact_common_history
from standalone.weather_pv_blueprint import history_range

START=datetime(2026,12,10)
END=START+timedelta(minutes=10)

def fixture(gen=True):
    buckets=[]
    for i in range(2):
        value=Decimal("-1.234567890123456789") if i==0 else None
        buckets.append(dict(start=START+timedelta(minutes=5*i),
            end=START+timedelta(minutes=5*(i+1)),covered_seconds=Decimal(300 if i==0 else 0),
            expected_seconds=Decimal(300),state="full" if i==0 else "missing",
            channels={ch:dict(positive_kwh=Decimal("0") if i==0 else None,
                              negative_kwh=Decimal("0.123456789012345678") if i==0 else None,
                              mean_kw=value) for ch in ("load","battery","grid","pv")},
            aligned_values={k:Decimal("0") if i==0 else None for k in ("pv1","pv2","soc","soc-other")},
            branch_values={k:value for k in ("load1","load2","battery1","battery2","grid1","grid2")},
            **({"generator_mean_kw":Decimal("0") if i==0 else None} if gen else {})))
    return serialize(dict(state="estimated",source_signature="a"*64,first=START,last=END,buckets=buckets,
        **({"generator_history":"verified_master_full_interval_v1","generator_source":"master_only"} if gen else {})))

class CompactHistoryTests(unittest.TestCase):
    def test_roundtrip_exact_decimal_null_and_unknown_schema(self):
        for gen in (False,True):
            original=fixture(gen)
            compact=compact_common_history(original)
            self.assertEqual(compact["bucket_format"],"common-compact-v1")
            self.assertLess(len(json.dumps(compact)),len(json.dumps(original)))
            restored=[]
            for row in compact["buckets"]:
                self.assertEqual(len(row),27+int(gen))
                b=dict(zip(("start","end","covered_seconds","expected_seconds","state"),row[:5]))
                b["channels"]={ch:dict(zip(("positive_kwh","negative_kwh","mean_kw"),row[5+3*i:8+3*i])) for i,ch in enumerate(("load","battery","grid","pv"))}
                b["aligned_values"]=dict(zip(("pv1","pv2","soc","soc-other"),row[17:21]))
                b["branch_values"]=dict(zip(("load1","load2","battery1","battery2","grid1","grid2"),row[21:27]))
                if gen:b["generator_mean_kw"]=row[27]
                restored.append(b)
            self.assertEqual(restored,original["buckets"])
            self.assertEqual({k:v for k,v in compact.items() if k not in ("buckets","bucket_format")},
                             {k:v for k,v in original.items() if k!="buckets"})
            original["buckets"][0]["new_evidence"]="preserve"
            self.assertIs(compact_common_history(original),original)
        empty={"state":"unavailable","buckets":[]}
        self.assertIs(compact_common_history(empty),empty)

    def test_endpoint_opt_in_default_and_empty_response(self):
        query=dict(net="1",method="aligned-v1",grid="utc5",key="load_power",start=serialize(START),end=serialize(END))
        with patch.dict("os.environ",{"RAKURS_HISTORY_CACHE_FILE":""}),patch("standalone.app.parallel_registered_devices",return_value=[]),patch("standalone.common_power_history.load_history",return_value=fixture()) as loader:
            def call(**extra):
                with app.test_request_context("/api/v1/history/range",query_string={**query,**extra}):
                    response=history_range()
                    self.assertEqual(response.status_code,200)
                    return response.get_json()
            full=call()
            packed=call(format="common-compact-v1")
            self.assertNotIn("bucket_format",full)
            self.assertEqual(packed,compact_common_history(full))
            self.assertEqual(call(format="full"),full)
            loader.return_value={"state":"unavailable","buckets":[]}
            self.assertEqual(call(format="common-compact-v1"),call())
