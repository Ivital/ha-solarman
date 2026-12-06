from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path
import json
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import energy_period_rollup as m

DAY=date(2026,12,1)
SIG="a"*64


def record(day,*,hours=None,fraction=D(1),signature=SIG):
    lo=m.utc_midnight(day)
    hi=m.utc_midnight(day+timedelta(days=1)) if hours is None else lo+timedelta(hours=hours)
    span=m.seconds(hi-lo)
    report={"state":"estimated","estimated":True,**{k:False for k in m.FLAGS},
            "method":m.COVERAGE_METHOD,"scope":"covered_segments_only","grid_source":"native_grid_report",
            "source_signature":signature,"first":lo,"last":hi,"covered_seconds":span*fraction,
            "excluded_seconds":span*(1-fraction),"coverage_pct":fraction*100,
            "net_charge_kwh":D(2),"net_discharge_kwh":D(1),"net_throughput_kwh":D(3),
            "gross_branch_throughput_kwh":D(4),"pv_kwh":D(4),"load_kwh":D(3),
            "grid_import_estimate_kwh":D(2),"grid_export_candidate_kwh":D(".1"),
            "balance_residual_kwh":D("1.9")}
    return m.day_record(day,report)


def devices():
    return [dict(id=i,slot_no=i,modbus_address=i,kind="inverter",member_verified=1,
                 transport_verified=1,serial_number="SER"+str(i),device_key="D"+str(i))
            for i in (1,2)]


def bindings():
    return [dict(device_id=i,channel=c,field_key="field_"+c,mapping_revision="f"*64)
            for i,c in m.KEYS]


class PeriodRollupTests(unittest.TestCase):
    def test_sum_only_covered_time_and_recompute_cycles(self):
        d=DAY+timedelta(days=2)
        cutoff=m.utc_midnight(d)+timedelta(hours=12)
        raw=[record(DAY),record(d,hours=6)]
        rows=json.loads(json.dumps(raw,default=str))
        out=m.aggregate(rows,DAY,"month",cutoff,D(30))
        self.assertEqual(out["elapsed_seconds"],216000)
        self.assertEqual(out["covered_seconds"],108000)
        self.assertEqual(out["coverage_pct"],50)
        self.assertEqual(out["available_days"],2)
        self.assertEqual(out["missing_days"],1)
        self.assertEqual(out["calendar_days"],31)
        self.assertEqual(out["net_throughput_kwh"],6)
        self.assertEqual(out["equivalent_cycles_estimate"],D(".1"))
        self.assertEqual(out["opposing_flow_turnover_kwh"],2)
        self.assertEqual(out["balance_residual_kwh"],D("3.8"))
        self.assertEqual(out["days"][1]["state"],"missing")
        self.assertFalse(out["physical_efficiency_verified"])

    def test_historical_partial_needs_rebuild(self):
        out=m.aggregate([record(DAY,hours=12)],DAY,"month",m.utc_midnight(DAY+timedelta(days=1)))
        self.assertEqual(out["days"][0]["state"],"needs_rebuild")
        self.assertEqual(out["state"],"unavailable")
        self.assertIsNone(out["net_throughput_kwh"])
        self.assertEqual(out["coverage_pct"],0)

    def test_duplicate_future_and_mixed_revision_refused(self):
        d=DAY+timedelta(days=1)
        end=m.utc_midnight(d+timedelta(days=1))
        for rows,cutoff in (([record(DAY),record(DAY)],end),
                            ([record(DAY),record(d,signature="b"*64)],end),
                            ([record(DAY)],m.utc_midnight(DAY)+timedelta(hours=1))):
            with self.assertRaises(ValueError):
                m.aggregate(rows,DAY,"month",cutoff)
        with self.assertRaises(ValueError):
            m.aggregate([record(DAY)],DAY,"month",end,expected_signature="b"*64)

    def test_coverage_and_energy_invariants(self):
        end=m.utc_midnight(DAY+timedelta(days=1))
        for key,value in (("covered_seconds",D(90000)),("coverage_pct",D(99)),
                          ("net_throughput_kwh",D(4)),("gross_branch_throughput_kwh",D(2)),
                          ("physical_loss_verified",True),("balance_residual_kwh",D(0)),
                          ("net_charge_kwh",D(-2)),("pv_kwh","NaN")):
            row=record(DAY)
            row["report"][key]=value
            with self.assertRaises(ValueError):
                m.aggregate([row],DAY,"month",end)

    def test_dst_and_year_boundaries(self):
        for day,hours in ((date(2026,3,29),23),(date(2026,10,25),25)):
            row=record(day)
            self.assertEqual(row["report"]["covered_seconds"],hours*3600)
            end=m.utc_midnight(day+timedelta(days=1))
            out=m.aggregate([row],day,"month",end)
            self.assertEqual(out["covered_seconds"],hours*3600)
        start=date(2026,1,1)
        out=m.aggregate([],start,"year",m.utc_midnight(date(2027,1,1)))
        self.assertEqual(out["calendar_days"],365)
        self.assertEqual(out["elapsed_days"],365)
        self.assertIsNone(out["net_charge_kwh"])
        self.assertEqual(out["coverage_pct"],0)

    def test_source_signature_is_stable_and_changes_with_revision_or_serial(self):
        p,b=devices(),bindings()
        sig=m.source_signature(p,b)
        self.assertEqual(sig,m.source_signature(p[::-1],b[::-1]))
        b[0]["mapping_revision"]="e"*64
        self.assertNotEqual(sig,m.source_signature(p,b))
        p[0]["serial_number"]="OTHER"
        self.assertNotEqual(m.source_signature(devices(),b),m.source_signature(p,b))
        with self.assertRaises(ValueError):
            m.source_signature(p,b[:-1])

if __name__=="__main__":
    unittest.main()
