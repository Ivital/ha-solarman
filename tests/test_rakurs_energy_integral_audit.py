from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import energy_integral_audit as a

T=datetime(2026,12,6,10)
def at(s):
    return T+timedelta(seconds=s)
def points(values):
    return [(at(t),D(v)) for t,v in values]


class EnergyIntegralTests(unittest.TestCase):
    def test_crossing_split_and_conservation(self):
        self.assertEqual(a.signed_area(D(2),D(-2),3600),(D(".5"),D(".5")))
        self.assertEqual(a.signed_area(D(-1),D(3),3600),(D("1.125"),D(".125")))
        self.assertEqual(a.signed_area(D(0),D(-2),3600),(D(0),D(1)))

    def test_exact_boundary_interpolation(self):
        out=a.integrate(points([(0,0),(60,6),(120,0)]),at(30),at(90))
        self.assertEqual(out["positive"],D(".075"))
        self.assertEqual(out["negative"],0)
        self.assertEqual(out["max_gap_seconds"],60)

    def test_missing_gap_duplicate_negative_pv(self):
        self.assertIsNone(a.integrate(points([(0,1),(121,1)]),at(1),at(120)))
        self.assertIsNone(a.integrate(points([(0,1),(60,1)]),at(-1),at(60)))
        self.assertIsNone(a.integrate(points([(0,-1),(60,1)]),at(0),at(60),nonnegative=True))
        with self.assertRaises(ValueError):
            a.integrate(points([(0,1),(0,2),(60,1)]),at(0),at(60))

    def test_counter_rejects_interior_reset_gap_short(self):
        for data,reason in (
            ([(0,100),(300,101),(600,99),(900,102)],"reset_or_duplicate"),
            ([(0,100),(301,101),(600,102),(900,103)],"counter_gap"),
            ([(0,100),(300,101)],"short_window"),
        ):
            self.assertEqual(a.counter_window(points(data),at(0),at(900))[1],reason)

    def test_local_peer_sum_and_opposite_share_exact_window(self):
        counter=points([(t,D(100)+D(t)/1800) for t in range(0,3601,300)])
        local=points([(t,-2) for t in range(0,3601,60)])
        peer=points([(t,-1) for t in range(0,3601,60)])
        r=a.compare_window(counter,local,peer,at(0),at(3600),"negative",False)
        self.assertEqual(r["state"],"comparable")
        for k,v in (("counter_delta",2),("local_kwh",2),("peer_kwh",1),("branch_gross_sum_kwh",3),("opposite_local_kwh",0)):
            self.assertAlmostEqual(r[k],D(v))
        self.assertFalse(r["aggregation_verified"])
        self.assertAlmostEqual(a.summarize([r])["sum_absolute_window_errors_kwh"]["local_kwh"],D(0))
        missing=a.compare_window(counter,local,peer[:-1],at(0),at(3600),"negative",False)
        self.assertEqual(missing["state"],"power_coverage_missing")
        self.assertIsNone(a.summarize([missing])["totals"]["counter_delta"])

    def test_evidence_query_units_and_limit(self):
        q=MagicMock(return_value=[{"t":at(0),"v":D(2500)}])
        binding=dict(device_id=1,field_id=1,mapping_revision="a"*64,signal_id=5,unit="W")
        self.assertEqual(a.query_points(q,binding,at(0),at(60)),[(at(0),D("2.5"))])
        sql,params=q.call_args.args
        self.assertIn("e.mapping_revision=%s",sql)
        self.assertIn("f.captured_at_utc=e.observed_at_utc",sql)
        self.assertIn("rakurs_modbus_poll_fingerprints",sql)
        self.assertEqual(params[-1],a.MAX_ROWS+1)

if __name__=="__main__":
    unittest.main()
