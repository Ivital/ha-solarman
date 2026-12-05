"""Independent pure diagnostics regressions, no database or plant traffic."""
from datetime import datetime,timedelta
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, MagicMock
from contextlib import redirect_stdout
from io import StringIO
import json

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from standalone import review_v90_energy_balance as m

T=datetime(2026,12,5,8,40)
def row(id,second,**extra):
    return dict(frame_id=id,stamp=T+timedelta(seconds=second),**extra)

class BalanceTests(unittest.TestCase):
    def test_pairs_are_bounded_unique_and_deterministic(self):
        a=[row(1,0),row(2,20),row(3,90)]
        b=[row(4,19),row(5,50),row(6,121)]
        got=m.pairs(a,b)
        self.assertEqual([(x["frame_id"],y["frame_id"],lag) for x,y,lag in got],[(2,4,1.0)])
        self.assertEqual(m.pairs([row(1,0)],[row(2,30)])[0][2],30)
        self.assertEqual(m.pairs([row(1,0)],[row(2,30.000001)]),[])

    def test_ac_same_wire_signed_and_residual(self):
        words=[0]*105
        def set32(lo,hi,n):
            raw=n&0xffffffff
            words[lo-604]=raw&65535
            words[hi-604]=raw>>16
        for i,v in enumerate([100,-200,300,200]):
            set32(622+i,687+i,v)
            set32(616+i,705+i,v)
        for i,v in enumerate([500,200,-100,600]):
            set32(633+i,691+i,v)
        for i,v in enumerate([600,0,200,800]):
            set32(650+i,656+i,v)
        words[672-604]=296;words[673-604]=377
        f=dict(start_address=604,words=words,frame_id=1,captured_at_utc=T)
        r=m.ac_row(f)
        self.assertEqual(r["grid"],[100,-200,300,200])
        self.assertEqual(r["local_balance_w"],0)
        self.assertEqual(r["pv_w"],673)
        self.assertIsNone(m.ac_row(dict(f,words=words[:104])))

    def test_battery_same_frame_only_and_signs(self):
        f=dict(start_address=587,words=[5200,96,0,(-1040)&65535,(-1000)&65535,0,0,(-1000)&65535],
               frame_id=1,captured_at_utc=T)
        r=m.battery_row(f)
        self.assertEqual(r["power_w"],-1040)
        self.assertEqual(r["vi_sum_w"],-1040)
        self.assertEqual(r["soc"],96)
        self.assertIsNone(m.battery_row(dict(f,words=f["words"][:-1])))

    def test_separate_power_and_state_frames_never_manufacture_vi(self):
        frame=dict(start_address=590,words=[669,1286,0,0,0],frame_id=3,captured_at_utc=T)
        power=m.battery_row(frame)
        self.assertEqual(power["power_w"],669)
        self.assertNotIn("volts",power)
        self.assertNotIn("vi_sum_w",power)
        self.assertIsNone(m.battery_state_row(frame))
        state=m.battery_state_row(dict(frame,start_address=587,words=[5200,96]))
        self.assertEqual(state["volts"],52)
        self.assertEqual(state["soc"],96)
        self.assertNotIn("power_w",state)
        with patch.object(m,"emit") as emit:
            m.report({1:[],2:[]},{1:[power],2:[power]},{1:[state],2:[state]})
        local=next(c.kwargs for c in emit.call_args_list if c.args[0]=="LOCAL_BATTERY")
        self.assertEqual(local["complete_vi_frames"],0)
        self.assertEqual(local["p_minus_vi_sum"],{"n":0})
        self.assertEqual(next(c.kwargs for c in emit.call_args_list if c.args[0]=="BATTERY_STATE_PAIR")["pairs"],1)

    def test_phase_hypothesis_no_mapping_change(self):
        a=row(1,0,grid=[10,100,900,1010])
        b=row(2,1,grid=[10,900,100,1010])
        scores=m.phase_scores([(a,b,1)],"grid")
        self.assertEqual(scores[0]["order"],"132")
        self.assertEqual(scores[0]["mae"],0)
        self.assertGreater(next(x for x in scores if x["order"]=="123")["mae"],0)

    def test_main_real_json_logger_all_frame_types_and_nonempty_report(self):
        # Only the database and wire-reader boundary are substituted. Exercise
        # main, read_frames, real emit, pairing and the populated report.
        devices=[dict(id=slot,slot_no=slot,serial_number=m.EXPECTED[slot][0],
                      modbus_address=slot) for slot in (1,2)]
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        seen=[]
        def read(cursor,sql,args=()):
            self.assertIs(cursor,cur)
            if sql.startswith("SELECT UTC_TIMESTAMP"):return [{"t":T+timedelta(seconds=10)}]
            if sql.startswith("SELECT d.id,d.serial_number"):return devices
            self.assertIn("b.mapping_revision=e.mapping_revision",sql)
            self.assertIn("e.frame_id=f.id",sql)
            slot,slave,serial,anchor,lower,upper,since,now,limit=args
            self.assertEqual((slave,serial),(slot,m.EXPECTED[slot][0]))
            seen.append((slot,anchor))
            if anchor=="p3_0184":
                start=604;words=[0]*105
                words[672-start]=296
                words[673-start]=377
                n=1
            elif anchor=="p3_0156":
                start=590;words=[669,1286,0,0,0];n=2
            elif anchor=="p3_0155":
                start=587;words=[5200,96];n=3
            else:self.fail(anchor)
            return [dict(device_id=slot,slave_id=slave,serial_number=serial,
                         frame_id=slot*10+n,captured_at_utc=T+timedelta(seconds=slot+n),
                         start_address=start,words=words)]
        output=StringIO()
        with patch.object(m,"connect",return_value=db),patch.object(m,"read_rows",side_effect=read),patch.object(m,"verified_frame",side_effect=lambda c,r:r),patch.object(sys,"argv",["review","--hours","24","--limit","2"]),redirect_stdout(output):
            m.main()
        events=[]
        for line in output.getvalue().splitlines():
            if line.startswith("RAKURS_V90_BALANCE_DIAGNOSTIC="):continue
            name,body=line.split(" ",1)
            events.append((name,json.loads(body)))
        frames=[body for name,body in events if name=="FRAME_COVERAGE"]
        self.assertEqual(len(frames),6)
        self.assertEqual({(x["slot"],x["frame_kind"]) for x in frames},
                         {(slot,kind) for slot in (1,2) for kind in ("ac","battery","battery_state")})
        self.assertTrue(all(x["accepted"]==1 for x in frames))
        self.assertEqual(len(seen),6)
        pairs=[body for name,body in events if name=="PAIR_COVERAGE"]
        self.assertEqual({x["frame_kind"]:x["pairs"] for x in pairs},{"ac":1,"battery":1})
        self.assertEqual(next(body for name,body in events if name=="FOUR_FRAME_HYPOTHESIS")["n"],1)
        self.assertFalse(next(body for name,body in events if name=="AGGREGATE_DECISION")["site_total_verified"])
        self.assertIn("RAKURS_V90_BALANCE_DIAGNOSTIC=PASS",output.getvalue())
        cur.execute.assert_called_once_with("START TRANSACTION READ ONLY")
        db.rollback.assert_called_once()
        db.commit.assert_not_called()
        db.close.assert_called_once()

    def test_stats_and_empty_report_do_not_certify(self):
        self.assertEqual(m.stats([]),{"n":0})
        self.assertEqual(m.stats([-2,0,4])["mae"],2)
        with patch.object(m,"emit") as emit:
            m.report({1:[],2:[]},{1:[],2:[]})
        decision=next(c.kwargs for c in emit.call_args_list if c.args[0]=="AGGREGATE_DECISION")
        self.assertFalse(decision["site_total_verified"])
        self.assertFalse(decision["phase_mapping_changed"])

if __name__=="__main__":unittest.main()
