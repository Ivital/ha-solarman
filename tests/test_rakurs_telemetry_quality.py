"""Offline cadence policy: absence is not a zero reading."""
import sys
import unittest
from pathlib import Path
from datetime import datetime,timedelta
from decimal import Decimal

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.telemetry_quality import summarize,group_conditions,specs

class QualityTests(unittest.TestCase):
    def setUp(self):
        self.lo=datetime(2026,12,9,12)
        self.hi=self.lo+timedelta(seconds=900)
    def points(self,*seconds):
        return [(self.lo+timedelta(seconds=s),Decimal(0)) for s in seconds]
    def test_zero_is_valid_and_gap_is_distinct_from_freshness(self):
        r=summarize(self.points(0,10,890,900),self.lo,self.hi,30)
        self.assertEqual(r["state"],"fresh")
        self.assertEqual(r["samples"],4)
        self.assertEqual(r["max_gap_seconds"],880)
        self.assertEqual(r["gaps_over_limit"],1)
    def test_no_samples_and_stale(self):
        self.assertEqual(summarize([],self.lo,self.hi,30)["state"],"missing")
        r=summarize(self.points(5,10,20),self.lo,self.hi,30)
        self.assertEqual(r["state"],"stale")
        self.assertEqual(r["window_max_unobserved_seconds"],880)
    def test_boundary_gap(self):
        r=summarize(self.points(100,890),self.lo,self.hi,120)
        self.assertEqual(r["first_offset_seconds"],100)
        self.assertEqual(r["latest_age_seconds"],10)
    def test_unavailable_is_not_healthy(self):
        r={"series":[dict(slot=1,group="core",state="unavailable")]}
        self.assertEqual(list(group_conditions(r))[0],(1,"core",None,None))
        r["series"].append(dict(slot=1,group="core",state="missing",window_max_unobserved_seconds=900,limit_seconds=30))
        self.assertEqual(list(group_conditions(r))[0],(1,"core",True,True))
    def test_policy(self):
        s=specs(1)
        self.assertEqual(s["field","p3_0150"][1],120)
        self.assertEqual(s["field","p3_0219"][1],30)
        self.assertEqual(s["field","p3_0139"][1],90)
    def test_shared_bms_current_is_master_only(self):
        master,slave=specs(1),specs(2)
        self.assertEqual(len(master),26)
        self.assertEqual(len(slave),25)
        self.assertEqual(set(master)-set(slave),{("field","p3_0119")})
        self.assertFalse(set(slave)-set(master))
        self.assertIn(("field","p3_0160"),master)
        self.assertIn(("field","p3_0160"),slave)

    def test_duplicate_evidence_fails_closed(self):
        with self.assertRaises(ValueError):
            summarize(self.points(10,10),self.lo,self.hi,30)

    def test_load_reads_samples_of_approved_identity_variant(self):
        """C060 -> C062: samples under the approved variant revision are fresh."""
        from standalone import telemetry_quality as q
        from standalone.verified_decode import rule_revision
        devices=[dict(id=i,slot_no=i,modbus_address=i,kind="inverter",
                      member_verified=1,transport_verified=1,
                      serial_number=sn,device_key="deye_inverter_"+str(i))
                 for i,sn in ((1,"2603200763"),(2,"2509010154"))]
        serial=devices[0]["serial_number"]
        identity={str(3+i):int.from_bytes(serial[2*i:2*i+2].encode(),"big") for i in range(5)}
        identity["18"]=49248
        changed=dict(identity,**{"18":49250})
        rule={"word_offsets":[0],"encoding":"s16","scale":"1"}
        base=rule_revision(rule,identity,serial,3,672,1)
        variant=rule_revision(rule,changed,serial,3,672,1)
        binding=dict(device_id=1,field_id=220,signal_id=None,rule_json=rule,
                     start_address=672,word_count=1,serial_number=serial,function_code=3,
                     identity_words_json=identity,mapping_revision=base,
                     identity_variants_json=[dict(base_revision=base,mapping_revision=variant,
                                                  identity=changed)],
                     field_key="p3_0220",unit="W",signal_key=None)
        now=self.hi
        seen=[]
        class Cursor:
            def __enter__(s): return s
            def __exit__(s,*a): return False
            def execute(s,sql,params=()):
                s.sql,s.params=sql,params
            def fetchall(s):
                if "UTC_TIMESTAMP" in s.sql:
                    return [{"utc":now}]
                if "FROM rakurs_decoder_bindings" in s.sql:
                    for column in ("identity_variants_json","identity_words_json","rule_json",
                                   "serial_number","function_code","start_address","word_count"):
                        self.assertIn("b."+column,s.sql.split(" FROM ")[0])
                    return [dict(binding)]
                seen.append(s.params)
                if variant in s.params:
                    return [{"t":now-timedelta(seconds=n),"v":Decimal(0)} for n in (20,10)]
                return []
        class DB:
            def cursor(s): return Cursor()
            def rollback(s): pass
            def close(s): pass
        report=q.load(DB,devices,{1})
        pv=[x for x in report["series"] if x["slot"]==1 and x["key"]=="p3_0220"][0]
        self.assertEqual(pv["state"],"fresh")
        self.assertTrue(any(base in p and variant in p for p in seen))

if __name__=="__main__":
    unittest.main(verbosity=2)
