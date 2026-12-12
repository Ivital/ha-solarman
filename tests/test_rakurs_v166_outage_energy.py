"""V166 #194: strict voltage frame and intersection accounting."""
import importlib.util
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]/"deploy/rakurs"
sys.path.insert(0,str(ROOT))
spec=importlib.util.spec_from_file_location("outage_audit",ROOT/"standalone/ops/audit_v166_outage_energy.py")
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
T=datetime(2026,12,11)
def t(s):return T+timedelta(seconds=s)
def points(*pairs):return [(t(s),D(str(v))) for s,v in pairs]
def volts(*pairs):return [(t(s),v) for s,v in pairs]

class OutageAuditTests(unittest.TestCase):
    def test_same_frame_not_timestamp_only(self):
        streams=[[{"t":T,"frame_id":1,"v":0}] for _ in range(3)]
        self.assertEqual(m.voltage_frames(streams),[(T,"all_low")])
        streams[1][0]["frame_id"]=2
        self.assertEqual(m.voltage_frames(streams),[(T,"unknown")])
        streams[1][0]["frame_id"]=1
        streams[1].append(dict(streams[1][0]))
        self.assertEqual(m.voltage_frames(streams),[(T,"unknown")])

    def test_voltage_states_and_null(self):
        def row(v):return [{"t":T,"frame_id":3,"v":v}]
        for values,state in [([230,230,230],"all_present"),([0,230,230],"mixed_or_intermediate"),
                             ([20,0,20],"all_low"),([100,100,100],"mixed_or_intermediate"),
                             ([None,0,0],"unknown"),([-1,0,0],"unknown")]:
            self.assertEqual(m.voltage_frames([row(v) for v in values]),[(T,state)])

    def test_common_energy_and_transition_unknown(self):
        v=volts((0,"all_low"),(60,"all_low"),(120,"all_present"),(180,"all_present"))
        load=[points((0,1),(60,1),(120,1),(180,1)),points((0,2),(60,2),(120,2),(180,2))]
        r=m.calculate(v,load,T,t(180))
        self.assertEqual(r["states"]["all_low"]["seconds"],60)
        self.assertEqual(r["states"]["all_low"]["load_kwh"],D(".05"))
        self.assertEqual(r["states"]["unknown"]["seconds"],60)
        self.assertIsNone(r["states"]["unknown"]["load_kwh"])
        self.assertEqual(r["states"]["all_present"]["load_kwh"],D(".05"))
        self.assertFalse(r["physical_outage_verified"])

    def test_missing_load_and_rejected_voltage_barriers(self):
        v=volts((0,"all_low"),(60,"unknown"),(120,"all_low"),(180,"all_low"))
        r=m.calculate(v,[points((0,2),(180,2)),points((120,0),(180,0))],T,t(180))
        self.assertEqual(r["states"]["unknown"]["seconds"],120)
        self.assertEqual(r["states"]["all_low"]["seconds"],60)
        self.assertEqual(r["states"]["all_low"]["load_covered_seconds"],0)
        self.assertIsNone(r["states"]["all_low"]["load_kwh"])
        r=m.calculate(v,[points((120,0),(180,0)),points((120,0),(180,0))],T,t(180))
        self.assertEqual(r["states"]["all_low"]["load_kwh"],0)

    def test_large_gap_and_no_extrapolation(self):
        r=m.calculate(volts((20,"all_low"),(160,"all_low")),[[],[]],T,t(180))
        self.assertEqual(r["states"]["unknown"]["seconds"],180)
        self.assertIsNone(r["states"]["all_low"]["load_kwh"])

    def test_invalid_load_value_breaks_segment(self):
        r=m.calculate(volts((0,"all_low"),(60,"all_low"),(120,"all_low")),
                      [points((0,2),(60,"NaN"),(120,2)),points((0,1),(120,1))],T,t(120))
        self.assertEqual(r["states"]["all_low"]["load_covered_seconds"],0)
        self.assertIsNone(r["states"]["all_low"]["load_kwh"])

if __name__=="__main__":unittest.main()
