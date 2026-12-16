"""V171 regressions for provenance barriers, time support and CSV parity."""
import csv
from datetime import date,datetime,timedelta
from decimal import Decimal as D
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import archive_integrity as gaps,site_history as history,energy_integral_audit as audit
from standalone.energy_common_window import estimate_window

T=datetime(2026,12,10)
def at(n):return T+timedelta(seconds=n)
def streams():
    return {(slot,ch):[(at(n),D(v)) for n in range(0,301,60)]
            for slot,ch,v in [(1,"pv",1),(2,"pv",2),(1,"load",2),(2,"load",2),
              (1,"battery",1),(2,"battery",0),(1,"grid",0),(2,"grid",0),
              (1,"external_ct",0),(1,"generator",0)]}
class ArchiveTests(unittest.TestCase):
    def test_grid_timeline_endpoint_agreement_and_unknown(self):
        def frame(t,state,fid):
            return {"t":at(t),"voltage_state":state,"frame_id":fid}
        rows=[frame(10,"normal_window",1),frame(20,"normal_window",2),
              frame(30,"all_low",3),frame(40,"all_low",4),frame(50,"unknown",None),
              frame(60,"all_low",6),frame(70,"normal_window",7),frame(130,"normal_window",8)]
        r=gaps.grid_timeline(rows,at(0),at(150))
        self.assertEqual(r["state_seconds"],dict(normal_window=D(10),all_low=D(10),
                         partial_low=D(0),outside_window=D(0),transition=D(20),unknown=D(110)))
        self.assertEqual([e["kind"] for e in r["events"]],["voltage_loss_candidate","voltage_return_candidate"])
        self.assertEqual([(e["first_frame_id"],e["last_frame_id"]) for e in r["events"]],[(2,3),(6,7)])
        self.assertEqual(sum(r["state_seconds"].values()),D(150))
        self.assertFalse(r["physical_verified"])
        self.assertFalse(r["continuous_outage_verified"])
    def test_grid_timeline_hour_split_and_day_limits(self):
        def frame(t):
            return {"t":at(t),"voltage_state":"all_low","frame_id":t}
        r=gaps.grid_timeline([frame(3590),frame(3610)],at(0),at(3620))
        self.assertEqual([h["state_seconds"]["all_low"] for h in r["hours"]],[D(10),D(10)])
        self.assertEqual([h["expected_seconds"] for h in r["hours"]],[D(3600),D(20)])
        for count in (23,24,25):
            r=gaps.grid_timeline([],at(0),at(count*3600))
            self.assertEqual(len(r["hours"]),count)
            self.assertEqual(r["state_seconds"]["unknown"],count*3600)
        with self.assertRaises(ValueError):
            gaps.grid_timeline([frame(10),frame(10)],at(0),at(100))

    def test_invalid_evidence_is_not_filtered_into_false_coverage(self):
        q=MagicMock(return_value=[{"t":at(0),"v":D(1000)},{"t":at(30),"v":None},{"t":at(60),"v":D(1000)}])
        b=dict(device_id=1,field_id=2,mapping_revision="a"*64,signal_id=3,unit="W",start_address=590)
        with patch("standalone.verified_decode.binding_span",return_value=1):
            result=audit.query_points(q,b,at(0),at(60),strict_span=True)
        self.assertTrue(result[1][1].is_nan())
        self.assertIsNone(audit.integrate(result,at(0),at(60)))
        self.assertIn("ELSE NULL END AS v",q.call_args.args[0])
        s=streams()
        s[1,"pv"]=[(at(0),D(1)),(at(30),D("NaN")),*s[1,"pv"][1:]]
        report=history.build(s,at(0),at(300))
        b=report["scenarios"]["native_branch_sum"]["buckets"][0]
        self.assertEqual(b["covered_seconds"],240)
        self.assertEqual(b["state"],"partial")
        self.assertIsNone(b["channels"]["pv"]["mean_kw"])
        self.assertEqual(b["channels"]["pv"]["covered_max_kw"],3)
    def test_rollup_stream_exact_boundaries_and_retry(self):
        from pymysql.err import OperationalError
        lo,hi=at(0),at(8*3600)
        cutoff=hi+timedelta(seconds=45)
        first=lo-timedelta(seconds=120)
        # Include both sides of a slice boundary and a rejected observation.
        edge=first+history.ROLLUP_MAX_SLICE
        rows=[(first,D(0)),(edge-timedelta(microseconds=1),D("NaN")),
              (edge,D(2)),(cutoff,D(3))]
        calls=[]
        def read(q,b,a,z,**kwargs):
            self.assertTrue(kwargs["strict_span"])
            self.assertEqual(kwargs["max_rows"],audit.MAX_COMMON_ROWS)
            calls.append((a,z))
            if z-a>timedelta(hours=3):raise OperationalError(3024,"timeout")
            return [(t,v) for t,v in rows if a<=t<=z]
        with patch.object(history,"query_points",side_effect=read):
            actual=history.rollup_stream(None,{},lo,hi,cutoff)
        self.assertEqual([(t,str(v)) for t,v in actual],[(t,str(v)) for t,v in rows])
        self.assertEqual(calls[0][0],first)
        self.assertGreater(len(calls),2)
    def test_rollup_stream_failure_and_total_limit(self):
        from pymysql.err import OperationalError
        lo,hi=at(0),at(300)
        for code in (3024,1142):
            with patch.object(history,"query_points",side_effect=OperationalError(code,"failure")) as q:
                with self.assertRaises(OperationalError):
                    history.rollup_stream(None,{},lo,hi,hi)
                q.assert_called_once()
        with patch.object(history,"MAX_COMMON_ROWS",2), patch.object(history,"query_points",
                side_effect=lambda q,b,a,z,**kw:[(a,D(1)),(z,D(2))]):
            with self.assertRaisesRegex(ValueError,"row limit"):
                history.rollup_stream(None,{},lo,at(8*3600),at(8*3600))
    def test_csv_parity_and_distinct_gen_grid_scopes(self):
        s=streams()
        s[1,"generator"]=[(at(n),D(2)) for n in range(0,301,60)]
        s[1,"external_ct"]=[(at(n),D(3)) for n in range(0,301,60)]
        r=history.build(s,at(0),at(300))
        r["source_signature"]="a"*64
        native=r["scenarios"]["native_branch_sum"]
        ct=r["scenarios"]["master_external_ct"]
        self.assertAlmostEqual(native["buckets"][0]["channels"]["generator"]["mean_kw"],D(2),delta=D("1e-12"))
        self.assertEqual(native["buckets"][0]["channels"]["grid"]["mean_kw"],0)
        self.assertAlmostEqual(ct["buckets"][0]["channels"]["grid"]["mean_kw"],D(3),delta=D("1e-12"))
        rows=list(csv.DictReader(io.StringIO(history.csv_rows(r))))
        self.assertEqual(len(rows),10)
        self.assertEqual(rows[0]["start_utc"],"2026-12-10T00:00:00.000000Z")
        for row in rows:
            original=r["scenarios"][row["grid_scope"]]["buckets"][0]["channels"][row["channel"]]
            self.assertEqual(D(row["mean_kw"]),original["mean_kw"])
        del s[1,"generator"]
        missing=history.build(s,at(0),at(300))
        self.assertTrue(all(x["state"]=="unavailable" for x in missing["scenarios"].values()))
        self.assertTrue(all(x["mean_kw"]=="" for x in csv.DictReader(io.StringIO(history.csv_rows(missing)))))
    def test_clipped_utc_boundaries(self):
        self.assertEqual(list(history.bounds(at(10),at(310))),[(at(10),at(300)),(at(300),at(310))])
    def test_observation_gaps_are_not_energy_coverage(self):
        points=[{"batch_id":"v100p_"+str(i)*32,"at":at(t),"state":state}
                for i,t,state in [(1,10,"available"),(2,20,"available"),(3,30,"missing_core_evidence"),(4,40,"available"),(5,90,"available")]]
        polls=[dict(poll_uid=p["batch_id"]+f"_{n:02d}", device_id=1+(n-1)%2,
                    poll_id=k*4+n, fingerprint_poll_id=k*4+n, frame_id=k*4+n, frame_status="ok",
                    status="complete", quality="good", request_count=1, response_count=1,
                    exception_count=0, captured_at_utc=p["at"]+timedelta(milliseconds=100*n))
               for k,p in enumerate(points) for n in range(1,5)]
        r=gaps.summarize(points,polls,at(0),at(100))
        self.assertEqual(r["supported_observation_seconds"],10)
        self.assertEqual(r["unsupported_seconds"],90)
        self.assertEqual(sum(x["seconds"] for x in r["gaps"]),90)
        self.assertEqual(r["reason_counts"]["decode_missing_or_rejected"],1)
        self.assertFalse(r["energy_coverage_claimed"])
    def test_poll_failure_and_absent_persistence_are_distinct(self):
        p={"batch_id":"v100p_"+"a"*32,"state":"incomplete_batch"}
        self.assertEqual(gaps.classify(p,[]),"poll_not_observed_or_not_persisted")
        row={"status":"failed","quality":"bad","response_count":0,"request_count":1,"exception_count":0,"fingerprint_poll_id":1}
        self.assertEqual(gaps.classify(p,[row]),"archived_poll_failed")
    def test_extrema_signed_sum_not_sum_of_independent_peaks(self):
        s=streams()
        s[1,"battery"]=[(at(n),D(2 if n==0 else 0)) for n in range(0,301,60)]
        s[2,"battery"]=[(at(n),D(0 if n==0 else 2)) for n in range(0,301,60)]
        r=estimate_window(s,at(0),at(300),site_grid="native_branch_sum",include_extrema=True)
        self.assertEqual(r["covered_extrema_kw"]["battery"],{"minimum":D(2),"maximum":D(2)})
    def test_v2_rollup_keeps_scope_and_excludes_historical_partial_day(self):
        from standalone import site_rollup as roll
        day=date(2026,12,10)
        lo=roll.utc_midnight(day)
        hi=lo+timedelta(minutes=5)
        s={k:[(lo+(t-T),v) for t,v in points] for k,points in streams().items()}
        r=history.build(s,lo,hi)
        r.update(source_signature="a"*64,source_cutoff_utc=hi)
        row=roll.record(day,r)
        current=roll.aggregate([row],day,"month",hi,"a"*64)
        self.assertEqual(current["scenarios"]["native_branch_sum"]["covered_seconds"],300)
        self.assertEqual(current["scenarios"]["master_external_ct"]["available_days"],1)
        later=roll.aggregate([row],day,"month",hi+timedelta(days=1),"a"*64)
        self.assertEqual(later["scenarios"]["native_branch_sum"]["covered_seconds"],0)
        self.assertEqual(later["scenarios"]["native_branch_sum"]["days"][-2]["state"],"needs_rebuild")
        with self.assertRaises(ValueError):
            roll.aggregate([row],day,"month",hi,"b"*64)
        with self.assertRaises(ValueError):
            roll.aggregate([row,row],day,"month",hi,"a"*64)
        row["scenarios"]["native_branch_sum"]["residual_kwh"]=D(42)
        with self.assertRaises(ValueError):roll.validate(row,day)
    def test_dst_local_days_are_not_assumed_24_hours(self):
        from standalone import site_rollup as roll
        for day,hours in [(date(2026,3,29),23),(date(2026,10,25),25)]:
            self.assertEqual((roll.utc_midnight(day+timedelta(days=1))-roll.utc_midnight(day)).total_seconds(),hours*3600)

if __name__=="__main__":unittest.main()
