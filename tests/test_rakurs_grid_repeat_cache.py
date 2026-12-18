"""Short-lived cache must never replace evidence or cache unavailable reports."""
import sys
from datetime import date
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import app as web

DEVICES=[{"id":i,"device_key":f"deye_inverter_{i}","slot_no":i,"kind":"inverter",
          "member_verified":1,"transport_verified":1,"serial_number":f"s{i}",
          "modbus_address":i,"parallel_role":"master" if i==1 else "slave"}
         for i in (1,2)]
DAY=date(2026,12,16)

class GridRepeatCacheTests(TestCase):
    def setUp(self):
        with web._READ_CACHE_LOCK:web._READ_CACHE.clear()
        self.clock=100
        self.patches=[patch.object(web,"monotonic",side_effect=lambda:self.clock),
                      patch.object(web,"read_cache_ttl",return_value=15),
                      patch("standalone.paired_snapshot.physical_pair",return_value={1:DEVICES[0],2:DEVICES[1]})]
        for p in self.patches:p.start();self.addCleanup(p.stop)
        self.addCleanup(web._READ_CACHE.clear)

    def read(self,kind="verified_grid_day",slot=1,query="",devices=None,state="available"):
        calls=[]
        def loader():
            calls.append(1)
            return {"state":state,"values":[1,2],"cutoff":"fixed"}
        with web.app.test_request_context("/?"+query):
            out=web.cached_grid_report(kind,DAY,DEVICES if devices is None else devices,loader,slot=slot)
            return out,len(calls),web.g.read_cache_state

    def test_hit_is_independent_copy_and_expires(self):
        first,n,state=self.read()
        self.assertEqual((n,state),(1,"miss"))
        first["values"].append(9)
        self.assertEqual(self.read(),({"state":"available","values":[1,2],"cutoff":"fixed"},0,"hit"))
        self.clock=115
        self.assertEqual(self.read()[1:],(1,"miss"))

    def test_fresh_and_scope(self):
        self.read()
        self.assertEqual(self.read(query="fresh=1")[1:],(1,"bypass"))
        self.assertEqual(self.read(slot=2)[1:],(1,"miss"))
        self.assertEqual(self.read(kind="verified_grid_state",slot=None)[1:],(1,"miss"))
        changed=[dict(d) for d in DEVICES];changed[0]["serial_number"]="changed"
        self.assertEqual(self.read(devices=changed)[1:],(1,"miss"))

    def test_unavailable_is_never_cached(self):
        self.assertEqual(self.read(state="unavailable")[1:],(1,"miss"))
        self.assertEqual(self.read(state="unavailable")[1:],(1,"miss"))
        self.assertEqual(self.read(state="available")[1:],(1,"miss"))
        self.assertEqual(self.read()[1:],(0,"hit"))

    def test_unverified_pair_bypasses(self):
        self.read()
        with patch("standalone.paired_snapshot.physical_pair",return_value=None):
            self.assertEqual(self.read()[1:],(1,"bypass"))

if __name__=="__main__":main()
