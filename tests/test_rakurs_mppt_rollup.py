"""MPPT rollup: common completed hours, true zero, gaps, DST."""
import json
import sys
import unittest
from pathlib import Path
from datetime import date,timedelta
from decimal import Decimal as D
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from standalone import mppt_rollup as m

class MPPTTest(unittest.TestCase):
    def test_binding_carries_exact_approved_identity_to_integrator(self):
        from standalone.verified_decode import rule_revision, approved_mapping_revisions
        devices=[dict(id=i,slot_no=i,modbus_address=i,kind="inverter",
                      member_verified=1,transport_verified=1,
                      serial_number=sn,device_key="deye_inverter_"+str(i))
                 for i,sn in ((1,"2603200763"),(2,"2509010154"))]
        serial=devices[0]["serial_number"]
        identity={str(3+i):int.from_bytes(serial[2*i:2*i+2].encode(),"big") for i in range(5)}
        identity["18"]=49248
        changed=dict(identity,**{"18":49250})
        rule={"word_offsets":[0],"encoding":"u16","scale":"1"}
        base=rule_revision(rule,identity,serial,3,672,1)
        variant=rule_revision(rule,changed,serial,3,672,1)
        row=dict(device_id=1,field_id=221,signal_id=42,rule_json=rule,
                 start_address=672,word_count=1,source_serial=serial,
                 field_key="p3_0221",unit="W",signal_key="pv1_power",
                 function_code=3,identity_words_json=identity,mapping_revision=base,
                 identity_variants_json=[dict(base_revision=base,
                    mapping_revision=variant,identity=changed)])
        trackers=[dict(slot=1,mppt=1,strings=1,panels_per_string=8,kwp=5.28)]
        def query(sql):
            for column in ("identity_words_json","identity_variants_json","function_code"):
                self.assertIn("b."+column,sql.split(" FROM ")[0])
            return [row.copy()]
        selected,signature=m.bindings(query,devices,trackers)
        self.assertEqual(approved_mapping_revisions(selected[1,1]),(base,variant))
        row["identity_variants_json"]=None
        selected,old_signature=m.bindings(query,devices,trackers)
        self.assertEqual(approved_mapping_revisions(selected[1,1]),(base,))
        self.assertEqual(signature,old_signature)

    def test_common_integral_and_missing(self):
        day=date(2026,12,11);lo=m.utc_midnight(day)
        trackers=[{"slot":1,"mppt":1,"kwp":5.28},{"slot":1,"mppt":2,"kwp":5.28},{"slot":2,"mppt":1,"kwp":13.2}]
        points=lambda p:[(lo+timedelta(minutes=i),D(p)) for i in range(121)]
        broken=points("2");broken=[p for i,p in enumerate(broken) if not 65<=i<=70]
        r=m.report(day,lo+timedelta(hours=2,minutes=12),trackers,{(1,1):points("1"),(1,2):points("0"),(2,1):broken},"a"*64)
        self.assertEqual(r["common_hours"],1)
        # Each 60-second trapezoid involves a recurring Decimal division.
        # Preserve the integrator precision and enforce sub-nWh accuracy here.
        self.assertAlmostEqual(D(r["common_kwh"]),D(3),delta=D("1e-12"))
        self.assertEqual(D(r["trackers"][1]["estimated_kwh"]),D(0))
        self.assertIsNone(r["hours"][1]["common_kwh"])
        self.assertIsNone(r["hours"][1]["values_kwh"][2])
        m.validate(r)
        r["hours"][1]["common_kwh"]="0"
        with self.assertRaises(ValueError):m.validate(r)
    def test_dst_and_no_data(self):
        for day,n in [(date(2026,3,29),23),(date(2026,10,25),25)]:
            r=m.report(day,m.utc_midnight(day+timedelta(days=1)),[{"slot":1,"mppt":1,"kwp":5.28}],{},"b"*64)
            self.assertEqual(r["calendar_hours"],n)
            self.assertIsNone(r["common_kwh"])
            m.validate(r)
    def test_bounded_timeout_split_preserves_rows_and_cap(self):
        from pymysql.err import OperationalError
        lo=m.utc_midnight(date(2026,12,7));hi=lo+timedelta(hours=4)
        mid=lo+timedelta(hours=2)
        data=[(lo,1),(mid,None),(mid,2),(mid+timedelta(microseconds=1),3),(hi,4)]
        sql="SELECT s.observed_at_utc AS t,CASE WHEN EXISTS ( test"
        calls=[]
        def query(sql,args):
            tag,a,b,limit=args
            self.assertEqual(tag,"binding")
            calls.append((a,b,limit))
            if b-a>timedelta(hours=2):raise OperationalError(3024,"timeout")
            return [row for row in data if a<=row[0]<=b][:limit]
        self.assertEqual(m.bounded_stream_query(query,sql,("binding",lo,hi,10)),data)
        self.assertEqual(calls[-1][0],mid+timedelta(microseconds=1))
        self.assertEqual(m.bounded_stream_query(query,sql,("binding",lo,hi,4)),data[:4])
    def test_bounded_timeout_fails_closed(self):
        from pymysql.err import OperationalError
        lo=m.utc_midnight(date(2026,12,7))
        sql="SELECT s.observed_at_utc AS t,CASE WHEN EXISTS ( test"
        for code,span in [(3024,1),(1142,4)]:
            calls=[]
            def query(sql,args):
                calls.append(args)
                raise OperationalError(code,"failure")
            with self.assertRaises(OperationalError):
                m.bounded_stream_query(query,sql,(lo,lo+timedelta(hours=span),10))
            self.assertEqual(len(calls),1)
if __name__=="__main__":unittest.main()
