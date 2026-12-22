"""Shared voltage windows, gaps and independent offline wire comparison."""
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import archive_integrity as ai
from manual_rakurs_v166_grid_frames import wire


def row(i=0, **kw):
    r = dict(observed_at_utc=datetime(2026,12,12)+timedelta(seconds=i),frame_id=i+1,
             l1=230,l2=230,l3=230,hz=50,load_w=1456,battery_w=-321)
    return {**r,**kw}


class GridFrames(unittest.TestCase):
    def test_zero_and_rejection_have_different_meaning(self):
        r = ai.grid_records([row(0,l1=0,l2=0,l3=0,hz=0),row(1,frame_id=None),
                             row(2,l1=None),row(3,l1=0),row(4,hz=0),row(5),row(6,hz=1000)])
        self.assertEqual(r["voltage_counts"],dict(all_low=1,unknown=3,partial_low=1,
                                                   outside_window=1,normal_window=1))
        self.assertEqual(r["zero_triplets"],1)
        self.assertEqual(r["rejected"],1)
        self.assertEqual(r["records"][0]["v0"],0)
        self.assertEqual(r["records"][0]["v5"],D("-0.321"))
        self.assertTrue(all(r["records"][1]["v"+str(i)] is None for i in range(6)))
        self.assertIsNone(r["records"][2]["v0"])
        self.assertIsNone(r["records"][6]["v3"])
        self.assertRaises(ValueError,ai.grid_records,[row(),row()])

    def test_live_same_frame_or_unknown(self):
        def reading(i,n):
            return dict(field_key=f"p3_{i:04d}",unit="Hz" if i==169 else "V",frame_id=5,
                        observed_at_utc=datetime(2026,12,12),value=n)
        d = dict(grid_voltage=[reading(i,230) for i in (162,163,164)],grid_frequency=reading(169,50))
        self.assertEqual(ai.grid_observation(d)["state"],"normal_window")
        d["grid_frequency"]["value"] = 40
        self.assertEqual(ai.grid_observation(d)["state"],"outside_window")
        d["grid_frequency"]["frame_id"] = 6
        self.assertEqual(ai.grid_observation(d),{"state":"unknown"})
        d["grid_frequency"] = None
        self.assertEqual(ai.grid_observation(d),{"state":"unknown"})

    def test_four_wire_values_across_two_slots(self):
        data=[]
        for slot in [1,2]:
            buf=bytearray(255 if slot==1 else 259)
            start=3 if slot==1 else 9
            struct.pack_into(">HHH",buf,start+28,2300,2101,2212)
            struct.pack_into(">H",buf,start+50,4997)
            data.append(dict(slot=slot,poll_uid="valid",frame_id=str(slot),response_hex=buf.hex(),
                             voltage_state="normal_window"))
        reference=wire(data)
        for slot in [1,2]:
            r=ai.grid_records([row(frame_id=slot,l2=D("210.1"),l3=D("221.2"),hz=D("49.97"))])
            self.assertEqual(reference[slot],(r["voltage_digest"],r["voltage_counts"]))

    def test_grid_chunks_fall_back_without_truncating(self):
        lo=datetime(2026,12,16)
        hi=lo+timedelta(hours=4)
        calls=[]
        def query(sql,args):
            start,end=args[-4:-2]
            calls.append((start,end))
            if end-start>timedelta(hours=2):
                return [None]*(ai.CHANNEL_ROWS+1)
            return []
        self.assertEqual(ai.day_frames(query,1,{},lo,hi,fields=ai.GRID_DAY_FIELDS),{})
        self.assertEqual(calls,[(lo,hi),(lo,lo+timedelta(hours=2)),
                                (lo+timedelta(hours=2),hi)])

    def test_dense_two_hour_chunk_is_not_truncated(self):
        lo=datetime(2026,12,16)
        calls=[]
        def query(sql,args):
            calls.append(args[-4:-2])
            return [None]*(ai.CHANNEL_ROWS+1)
        with self.assertRaisesRegex(ValueError,"Daily frames overflow"):
            ai.day_frames(query,1,{},lo,lo+timedelta(hours=4),fields=ai.GRID_DAY_FIELDS)
        self.assertEqual(len(calls),2)

    def test_battery_chunk_size_unchanged(self):
        lo=datetime(2026,12,16)
        calls=[]
        def query(sql,args):
            calls.append(args[-4:-2])
            return []
        ai.day_frames(query,1,{},lo,lo+timedelta(hours=4))
        self.assertEqual(calls,[(lo,lo+timedelta(hours=3)),
                                (lo+timedelta(hours=3),lo+timedelta(hours=4))])


class SelectedPhaseVector(unittest.TestCase):
    def test_explicit_grid_and_output_maps(self):
        grid=ai.phase_vector_fields("grid")
        output=ai.phase_vector_fields("output")
        self.assertEqual(grid["u0"][1],(598,))
        self.assertEqual(grid["i2"][1],(615,))
        self.assertEqual(grid["p2"][1],(618,707))
        self.assertEqual(output["u2"][1],(629,))
        self.assertEqual(output["i2"][1],(632,))
        self.assertEqual(output["p2"][1],(635,693))
        self.assertEqual(output["hz"][1],(638,))
        self.assertRaises(ValueError,ai.phase_vector_fields,"ups")

    def test_native_q_angle_and_unknown_direction(self):
        row=dict(u0=200,i0=5,p0=800,u1=200,i1=5,p1=-800,u2=200,i2=0,p2=0,hz=50)
        q={"raw_s16":[-60,60,0]}
        phases,t=ai.phase_vector_values(row,q,"grid")
        self.assertAlmostEqual(phases[0]["angle_deg"],-36.8698976458)
        self.assertAlmostEqual(phases[1]["angle_deg"],143.1301023542)
        self.assertEqual(phases[0]["direction"],"native_q_provisional")
        self.assertEqual(phases[0]["q_var"],-600)
        self.assertIsNone(phases[2]["angle_deg"])
        self.assertEqual(t["s_va"],2000)
        self.assertEqual(t["q_var"],0)
        self.assertEqual(t["p_w"],0)
        self.assertEqual(t["pf"],0)
        phases,t=ai.phase_vector_values(row,q,"output")
        self.assertTrue(all(r["q_var"] is None for r in phases))
        self.assertIsNone(t["q_var"])
        self.assertEqual(phases[0]["direction"],"ambiguous")
        self.assertIsNone(phases[0]["angle_deg"])
        self.assertEqual(phases[0]["q_raw_s16"],-60)

    def test_inconsistent_and_missing_measurements_are_not_invented(self):
        row=dict(u0=200,i0=1,p0=900,u1=200,i1=5,p1=800,u2=None,i2=3,p2=None,hz=0)
        phases,t=ai.phase_vector_values(row,{"raw_s16":[10,900,0]},"grid")
        self.assertEqual(phases[0]["direction"],"unavailable")
        self.assertIsNone(phases[0]["pf"])
        self.assertIsNone(phases[0]["angle_deg"])
        self.assertEqual(phases[1]["direction"],"ambiguous")
        self.assertIsNone(phases[1]["angle_deg"])
        self.assertIsNone(t["s_va"])
        self.assertIsNone(t["p_w"])
        self.assertEqual(t["frequency_hz"],0)

    def test_selected_frame_mismatch_cannot_fetch_q(self):
        stamp=datetime(2026,12,18,6)
        db=MagicMock()
        with patch.object(ai,"physical_pair",return_value={1:{"id":1},2:{"id":2}}), \
             patch.object(ai,"day_bindings",return_value={}), \
             patch.object(ai,"day_frames",return_value={"batch":{"frame_id":9,"observed_at_utc":stamp}}) as day, \
             patch.object(ai,"phase_vector_q") as q:
            report=ai.selected_phase_vector(db,[],1,"grid",stamp,8)
            self.assertEqual(report["state"],"unavailable")
            q.assert_not_called()
            self.assertEqual(day.call_args.args[2:4],({},stamp))
            self.assertEqual(day.call_args.args[4],stamp+timedelta(microseconds=1))
        db.rollback.assert_called_once()

    def test_slave_ct_never_used(self):
        db=MagicMock()
        with patch.object(ai,"physical_pair",return_value={1:{},2:{}}):
            report=ai.selected_phase_vector(db,[],2,"grid",datetime(2026,12,18),1)
        self.assertEqual(report["state"],"unavailable")
        db.cursor.assert_not_called()

    def test_q_tie_is_not_resolved_to_an_arbitrary_sign(self):
        stamp=datetime(2026,12,18,6)
        def query(sql,args):
            self.assertEqual(args[2:4],(stamp-timedelta(seconds=5),stamp+timedelta(seconds=5)))
            return [{"captured_at_utc":stamp-timedelta(seconds=1)},
                    {"captured_at_utc":stamp+timedelta(seconds=1)}]
        self.assertIsNone(ai.phase_vector_q(query,1,stamp,"grid"))


    def test_q_exact_words_and_wire_validation(self):
        stamp=datetime(2026,12,18,6)
        f=dict(poll_id=5,frame_id=7,transport="gateway",observed_at_utc=stamp,
               captured_at_utc=stamp,start_address=709,requested_count=7,
               request_bytes=b"request",response_bytes=b"response")
        raw=[dict(poll_id=5,frame_id=7,register_address=709+k,raw_uint16=v,
                  function_code=3,observed_at_utc=stamp,quality="good",ingest_source="rakurs_full_scan")
             for k,v in enumerate([0,65535,2,65533,4,5,6])]
        with patch("standalone.modbus_wire.verify_read") as wire:
            report=ai.phase_vector_q(MagicMock(side_effect=[[f],raw]),1,stamp,"grid")
            self.assertEqual(report["raw_s16"],[-1,2,-3])
            self.assertEqual(report["scale_var"],10)
            wire.assert_called_once()
            report=ai.phase_vector_q(MagicMock(side_effect=[[f],raw]),1,stamp,"output")
            self.assertEqual(report["raw_s16"],[4,5,6])
            self.assertIsNone(report["scale_var"])
            wire.side_effect=ValueError("bad wire")
            self.assertIsNone(ai.phase_vector_q(MagicMock(side_effect=[[f],raw]),1,stamp,"grid"))
        raw[1]["observed_at_utc"]=stamp+timedelta(microseconds=1)
        self.assertIsNone(ai.phase_vector_q(MagicMock(side_effect=[[f],raw]),1,stamp,"grid"))

    def test_paired_grid_power_sum_and_tolerance(self):
        # Real paired readings (21.12 13:04:30): L2/L3 exceed S by 1.0–1.6%.
        row=dict(u0=229.7,i0=15.4175,p0=3479,u1=229.7,i1=15.0,p1=3481,u2=229.7,i2=14.9464,p2=3489,hz=50)
        q={"raw_s16":[-47,-27,-39]}
        phases_single,_=ai.phase_vector_values(row,q,"grid",paired_power=False)
        self.assertEqual(phases_single[1]["direction"],"unavailable")
        self.assertEqual(phases_single[2]["direction"],"unavailable")
        phases,totals=ai.phase_vector_values(row,q,"grid",paired_power=True)
        self.assertEqual([r["direction"] for r in phases],["native_q_provisional"]*3)
        self.assertEqual(phases[1]["pf"],1)
        self.assertEqual(totals["pf"],1)
        # Still reject >2.5% excess even for paired grid.
        bad=dict(row,p1=3600)
        phases_bad,_=ai.phase_vector_values(bad,q,"grid",paired_power=True)
        self.assertEqual(phases_bad[1]["direction"],"unavailable")

    def test_selected_phase_vector_sums_paired_external_ct_without_doubling(self):
        stamp=datetime(2026,12,22,15,4,41,690107)
        stamp2=stamp+timedelta(seconds=0.55533)
        row1=dict(frame_id=2242930,observed_at_utc=stamp,u0=222.3,i0=7.48,p0=999,
                  u1=223.5,i1=2.40,p1=122,u2=230.3,i2=2.47,p2=231,hz=50.04)
        row2=dict(frame_id=2242931,observed_at_utc=stamp2,p0=699,p1=307,p2=231)
        q={"frame_id":2242934,"at":stamp+timedelta(seconds=1.889),"skew_seconds":1.889,"raw_s16":[-12,0,0]}
        db=MagicMock()
        with patch.object(ai,"physical_pair",return_value={1:{"id":1},2:{"id":2}}), \
             patch.object(ai,"day_bindings",return_value={}), \
             patch.object(ai,"day_frames",side_effect=[{"v100p_abc":row1},{"v100p_abc":row2}]), \
             patch.object(ai,"phase_vector_q",return_value=q):
            rep=ai.selected_phase_vector(db,[],1,"grid",stamp,2242930)
        self.assertEqual(rep["power_source"],"paired_external_ct_sum")
        self.assertEqual(rep["p_pair"]["frame_id"],2242931)
        self.assertEqual(rep["phases"][0]["p_w"],1698)
        self.assertEqual(rep["phases"][0]["direction"],"native_q_provisional")
        self.assertAlmostEqual(rep["totals"]["p_w"],2589)
        # Missing Deye#2 frame must keep MASTER-only P, never fabricate 2*P1.
        with patch.object(ai,"physical_pair",return_value={1:{"id":1},2:{"id":2}}), \
             patch.object(ai,"day_bindings",return_value={}), \
             patch.object(ai,"day_frames",side_effect=[{"v100p_abc":row1},{}]), \
             patch.object(ai,"phase_vector_q",return_value=q):
            rep_single=ai.selected_phase_vector(db,[],1,"grid",stamp,2242930)
        self.assertEqual(rep_single["power_source"],"master_external_ct_only")
        self.assertIsNone(rep_single["p_pair"])
        self.assertEqual(rep_single["phases"][0]["p_w"],999)
