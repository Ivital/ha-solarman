"""V166 #194: exact complete interval attribution, unknown is never outage."""
from datetime import datetime,timedelta
from decimal import Decimal
import sys
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.common_load_profile import (grid_state_report,voltage_state,GRID_FIELDS,grid_evidence_rows,
    ct_signed_report,CT_FIELDS,CT_ADDRESSES,CT_WORD_OFFSETS,zero_export_setting)


class GridStateLoadTests(unittest.TestCase):
    def test_classification(self):
        def check(v,h):
            return voltage_state(dict(zip(GRID_FIELDS,(*v,h))))
        self.assertEqual(check((230,231,229),50),"normal_window")
        self.assertEqual(check((0,2,30),0),"all_low")
        self.assertEqual(check((0,230,230),50),"partial_low")
        self.assertEqual(check((100,230,230),50),"outside_window")
        self.assertEqual(check((230,230,230),42),"outside_window")
        self.assertEqual(check((-1,230,230),50),"unknown")
        self.assertEqual(check((230,230,230),"NaN"),"unknown")

    def test_intervals(self):
        lo=datetime(2026,12,12)
        step=timedelta(minutes=5)
        hi=lo+4*step
        def at(s):return lo+timedelta(seconds=s)
        records=[]
        def frame(s,v,h):
            for k,x in zip(GRID_FIELDS,(*v,h)):
                records.append(dict(frame_id=s,at_utc=at(s),field_key=k,unit=GRID_FIELDS[k],value_decimal=x))
        for s in range(0,301,10):frame(s,(0,0,0),0)
        for s in range(310,601,10):frame(s,(230,230,230),50)
        for s in range(610,1201,10):frame(s,(230,230,230),50)
        hist={"buckets":[{"start":lo+i*step,"end":lo+(i+1)*step,
                         "state":"full" if i!=2 else "missing",
                         "channels":{"load":{"mean_kw":12 if i!=2 else None}}} for i in range(4)]}
        r=grid_state_report(records,hist,lo,hi,hi)
        self.assertEqual(r["states"]["all_low"]["energy_kwh"],Decimal(1))
        self.assertEqual(r["states"]["unknown"]["energy_kwh"],Decimal(1))
        self.assertEqual(r["states"]["normal_window"]["seconds"],600)
        self.assertEqual(r["states"]["normal_window"]["load_seconds"],300)
        self.assertEqual(r["states"]["normal_window"]["energy_kwh"],Decimal(1))
        self.assertEqual(sum(v["seconds"] for v in r["states"].values()),1200)
        self.assertFalse(r["outage_verified"])
        # A new gap must never become an outage, and future time is excluded.
        r=grid_state_report([x for x in records if not 100<x["frame_id"]<180],hist,lo,hi,at(350))
        self.assertEqual(r["states"]["all_low"]["seconds"],0)
        self.assertEqual(r["states"]["unknown"]["seconds"],350)
        self.assertEqual(r["elapsed_seconds"],350)

    def test_indexed_reader_retains_invalid_frame(self):
        lo=datetime(2026,12,12);hi=lo+timedelta(minutes=5)
        calls=[]
        keys=list(GRID_FIELDS)
        def query(sql,args):
            calls.append(sql)
            if len(calls)==1:
                return [dict(field_id=i+1,mapping_revision="a"*64,signal_id=None,
                    start_address=address,word_count=1,field_key=k,unit=GRID_FIELDS[k])
                    for i,(k,address) in enumerate(zip(keys,(598,599,600,609)))]
            return [dict(frame_id=None,at_utc=lo,value_decimal=0)]
        data=grid_evidence_rows(query,"serial",lo,hi)
        self.assertEqual(len(calls),5)
        self.assertTrue(all("FORCE INDEX (PRIMARY)" in s and "LEFT JOIN" in s for s in calls[1:]))
        self.assertEqual(len(data),4)
        self.assertTrue(all(r["frame_id"] is None for r in data))
        r=grid_state_report(data,{"buckets":[]},lo,hi,hi)
        self.assertEqual(r["states"]["unknown"]["seconds"],300)
        self.assertEqual(r["states"]["all_low"]["seconds"],0)

    def test_primary_join_hint_preserves_every_left_join_predicate(self):
        lo=datetime(2026,12,11);hi=lo+timedelta(days=1)
        from standalone.common_load_profile import GRID_ADDRESSES
        def capture(prefer):
            calls=[]
            def query(sql,args):
                calls.append((sql,args))
                if len(calls)==1:
                    return [dict(field_id=i+1,mapping_revision="a"*64,signal_id=None,
                        start_address=GRID_ADDRESSES[k],word_count=1,field_key=k,unit=GRID_FIELDS[k])
                        for i,k in enumerate(GRID_FIELDS)]
                return [dict(frame_id=None,at_utc=lo,value_decimal=0,poll_uid=None)]
            data=grid_evidence_rows(query,"serial",lo,hi,primary_joins=prefer)
            return calls,data
        old,a=capture(False)
        new,b=capture(True)
        self.assertEqual(a,b)
        self.assertEqual(len(old),len(new))
        for (x,px),(y,py) in zip(old,new):
            self.assertEqual(px,py)
            for table,alias in (("rakurs_decoded_evidence","e"),("rakurs_modbus_frames","f"),
                                ("rakurs_modbus_poll_runs","p"),("rakurs_modbus_poll_fingerprints","fp")):
                y=y.replace("LEFT JOIN "+table+" "+alias+" FORCE INDEX (PRIMARY)",
                            "LEFT JOIN "+table+" "+alias)
            self.assertEqual(x,y)
        self.assertEqual(new[1][0].count("FORCE INDEX (PRIMARY)"),5)
        self.assertEqual(grid_state_report(b,{"buckets":[]},lo,hi,hi)["states"]["unknown"]["seconds"],86400)

    def test_ct_reader_uses_commissioned_sparse_signed32(self):
        from standalone.commission_power_fields import definitions
        lo=datetime(2026,12,12);hi=lo+timedelta(minutes=5)
        rows=[]
        for i,d in enumerate(x for x in definitions() if x["field_key"] in CT_FIELDS):
            rows.append(dict(field_id=i+1,mapping_revision="a"*64,signal_id=None,
                start_address=min(d["addresses"]),word_count=len(d["addresses"]),
                rule_json=d["rule"],field_key=d["field_key"],unit=d["unit"]))
        calls=[]
        def query(sql,args):
            calls.append(sql)
            if "FROM rakurs_decoder_bindings" in sql:
                return rows
            return [dict(frame_id=1,at_utc=lo,value_decimal=0)]
        def read():
            return grid_evidence_rows(query,"serial",lo,hi,fields=CT_FIELDS,
                                      addresses=CT_ADDRESSES,word_offsets=CT_WORD_OFFSETS)
        self.assertEqual(len(read()),4)
        self.assertEqual(len(calls),5)
        self.assertTrue(all(r["word_count"]==2 for r in rows))
        old=rows[0]
        rows[0]={**old,"word_count":1}
        with self.assertRaises(ValueError):read()
        rows[0]={**old,"rule_json":{**old["rule_json"],"word_offsets":[0,1]}}
        with self.assertRaises(ValueError):read()
        rows[0]={**old,"rule_json":{**old["rule_json"],"signed":False}}
        with self.assertRaises(ValueError):read()

    def test_ct_signed_native_and_gap(self):
        lo=datetime(2026,12,12);hi=lo+timedelta(minutes=1)
        data=[]
        for s,values in [(0,(10,-2,0,8)),(10,(20,-1,0,19)),(20,(0,0,0,0)),(30,(2,3,4,100)),(40,(-2,-3,-4,-9)),(50,(-2,-3,-4,-9))]:
            for k,v in zip(CT_FIELDS,values):
                data.append(dict(frame_id=s,at_utc=lo+timedelta(seconds=s),field_key=k,unit="W",value_decimal=v))
        r=ct_signed_report(data,lo,hi,hi)
        self.assertEqual(r["accepted_frames"],5)
        self.assertEqual(r["rejected_timestamps"],1)
        self.assertEqual(r["mixed_phase_frames"],2)
        self.assertEqual(r["supported_seconds"],30)
        self.assertEqual(r["unsupported_seconds"],30)
        self.assertEqual(r["phases"]["L2"]["counts"],{"positive":0,"negative":4,"zero":1})
        self.assertEqual(r["phases"]["L2"]["endpoint_seconds"]["negative"],20)
        self.assertEqual(r["phases"]["L2"]["endpoint_seconds"]["transition"],10)
        self.assertFalse(r["physical_direction_verified"])
        self.assertFalse(r["continuous_compliance_established"])
        self.assertEqual(ct_signed_report([],lo,hi,hi)["state"],"unavailable")

    def test_zero_export_setpoint(self):
        row=dict(field_key="p3_0023",registers_json="[104]",unit="W",physical_verified=1,
                 binding_active=1,value_decimal="20",age_seconds=29,observed_at_utc=datetime(2026,12,12))
        self.assertEqual(zero_export_setting([row],1)["value_w"],20)
        self.assertEqual(zero_export_setting([row],1)["state"],"fresh")
        self.assertFalse(zero_export_setting([row],1)["mode_verified"])
        self.assertEqual(zero_export_setting([{**row,"age_seconds":217}],2)["state"],"archived")
        self.assertIsNone(zero_export_setting([{**row,"physical_verified":0}],1)["value_w"])
        self.assertIsNone(zero_export_setting([row,row],1)["value_w"])

    def test_load_phase_comparison_raw_signed32(self):
        from standalone.common_load_profile import load_comparison_report,LOAD_GROUP_NAMES
        from standalone.site_measurement import GROUPS
        lo=datetime(2026,12,12);hi=lo+timedelta(minutes=5)
        at=lo+timedelta(minutes=4)
        reports=[];raw=[]
        for slot in (1,2):
            fields={}
            for name,v in zip(LOAD_GROUP_NAMES,((-2,10,20,28),(0,5,10,15),(2,7,20,30))):
                keys,total,low,high=GROUPS[name]
                for k,a,b,x in zip((*keys,total),low,high,v):
                    fields[k]=dict(value=x,unit="W",frame_id=slot,observed_at_utc=at)
                    for address,word in ((a,x&65535),(b,(x>>16)&65535)):
                        raw.append(dict(device_id=slot,address=address,uint16=word,frame_id=slot,observed_at_utc=at))
            for n,v in enumerate((1,2,3)):
                fields["p3_%04d"%(188+n)]=dict(value=v,unit="A",frame_id=slot,observed_at_utc=at)
            reports.append(dict(device_id=slot,fields=fields))
        paired=dict(state="available",wire_verified=True,capture_layout="wide_v100",batch_id="batch",first_at=at,at=at,devices=reports,raw_diagnostics=raw)
        r=load_comparison_report(paired,lo,hi)
        self.assertEqual(r["state"],"available")
        self.assertEqual(r["devices"][0]["groups"]["output"]["words"][0]["signed32_w"],-2)
        self.assertEqual(r["devices"][0]["groups"]["load_consumption"]["residual_w"],-1)
        self.assertFalse(r["devices"][0]["groups"]["load_consumption"]["sum_matches"])
        self.assertEqual(r["devices"][0]["differences_w"]["output_minus_ups"],[-2,5,10,13])
        self.assertEqual(r["devices"][0]["ac_reports"]["output_current"]["values"],[1,2,3])
        self.assertIsNone(r["devices"][0]["ac_reports"]["ups_voltage"]["values"])
        self.assertFalse(r["devices"][0]["office_phase_current_verified"])
        self.assertEqual(r["devices"][1]["ac_reports"]["external_ct_current"]["source_scope"],"secondary_report_diagnostic_only")
        self.assertFalse(r["interval_mean"])
        self.assertFalse(r["physical_boundary_verified"])
        self.assertFalse(r["alternative_encoding_verified"])
        self.assertEqual(load_comparison_report({**paired,"at":hi},lo,hi)["state"],"unavailable")
        raw[0]["uint16"]=0
        r=load_comparison_report(paired,lo,hi)
        self.assertEqual(r["devices"][0]["groups"]["output"]["state"],"unavailable")
        self.assertIsNone(r["devices"][0]["differences_w"]["output_minus_ups"])
        self.assertEqual(r["devices"][1]["groups"]["output"]["state"],"available")

    def test_load_interval_discovery_uses_completed_frame_and_strict_bounds(self):
        from unittest.mock import patch
        from standalone.common_load_profile import read_load_interval_comparison
        lo=datetime(2026,12,12);hi=lo+timedelta(minutes=5)
        devices=[dict(id=n,slot_no=n,modbus_address=n,kind="inverter",
                      member_verified=1,transport_verified=1,serial_number=str(n),
                      device_key="deye_inverter_"+str(n)) for n in (1,2)]
        uid1="v100p_"+"a"*32+"_04";uid2="v100p_"+"b"*32+"_04"
        at1=hi-timedelta(seconds=1);at2=hi-timedelta(seconds=11)
        def query(sql,args):
            self.assertIn("RIGHT(p.poll_uid,3)='_04'",sql)
            self.assertIn("f.captured_at_utc < %s",sql)
            self.assertIn("LIMIT 4",sql)
            self.assertEqual(args[-2:],(lo,hi))
            return [{"poll_uid":uid1,"at_utc":at1},{"poll_uid":uid2,"at_utc":at2}]
        good={"state":"available","devices":[{"groups":{"output":{"state":"available"}}}]}
        with patch("standalone.paired_snapshot.load_paired_snapshot",side_effect=[
                {"state":"available","at":at1},{"state":"available","at":at2}]) as loader, \
             patch("standalone.common_load_profile.load_comparison_report",side_effect=[
                 {"state":"unavailable","reason":"outside_selected_interval"},good]):
            r=read_load_interval_comparison(query,devices,lo,hi)
        self.assertEqual(r["state"],"available")
        self.assertEqual(r["selection_attempts"],2)
        self.assertEqual(loader.call_args_list[0].args[2],at1)
        self.assertEqual(loader.call_args_list[0].kwargs["batch_uid"],uid1)
        self.assertEqual(loader.call_args_list[1].kwargs["batch_uid"],uid2)
        with patch("standalone.paired_snapshot.load_paired_snapshot") as loader:
            r=read_load_interval_comparison(lambda s,a:[{"poll_uid":uid1,"at_utc":hi}],devices,lo,hi)
            loader.assert_not_called()
        self.assertEqual(r["state"],"unavailable")

    def test_phase_history_exact_pair_and_gap_barriers(self):
        from standalone.common_load_profile import phase_history_report,LOAD_PHASE_FIELDS
        lo=datetime(2026,12,12);hi=lo+timedelta(minutes=10)
        records={1:[],2:[]}
        for s in range(-10,611,10):
            for slot in (1,2):
                at=lo+timedelta(seconds=s,milliseconds=slot*100)
                uid="v100p_"+("%032x"%(s+11))+"_0"+str(slot)
                for k,v in zip(LOAD_PHASE_FIELDS,(10*slot,20*slot,-5*slot,25*slot)):
                    records[slot].append(dict(frame_id=(s+11)*10+slot,at_utc=at,field_key=k,unit="W",value_decimal=v,poll_uid=uid))
        report=phase_history_report(records,lo,hi,hi+timedelta(seconds=15))
        self.assertEqual(report["complete_buckets"],2)
        self.assertEqual(report["buckets"][0]["branch_sum_mean_w"],[30,60,-15,75])
        self.assertEqual(report["buckets"][0]["slot_means_w"],[[10,20,-5,25],[20,40,-10,50]])
        self.assertFalse(report["aggregation_verified"])
        self.assertEqual(report["buckets"][0]["covered_seconds"],300)
        # Exercise the actual Flask handler/JSON serializer, including
        # fractional seconds on both nested source timestamps.
        from standalone import app as web, grid_load_blueprint as grid_load_routes
        from unittest.mock import patch
        with web.app.test_request_context("/api/v1/load/phase-history?start=2026-12-12T00:00:00Z&end=2026-12-12T00:10:00Z"), \
             patch.object(web,"parallel_registered_devices",return_value=[]), \
             patch("standalone.common_load_profile.read_phase_history",return_value=report):
            payload=grid_load_routes.load_phase_history().get_json()
        for b in payload["buckets"]:
            for label in ("first_support","last_support"):
                support=b[label]
                parsed=[datetime.fromisoformat(v.replace("Z","+00:00")) for v in support["slot_times"]]
                self.assertEqual(parsed[1]-parsed[0],timedelta(milliseconds=100))
                self.assertEqual(parsed[1],datetime.fromisoformat(support["logical_at"].replace("Z","+00:00")))
                self.assertTrue(all(v.endswith("Z") for v in support["slot_times"]))
        # A missing phase in a known pair is a barrier, not a bridge.
        records[2]=[r for r in records[2] if not (r["at_utc"]==lo+timedelta(seconds=120,milliseconds=200) and r["field_key"]==next(iter(LOAD_PHASE_FIELDS)))]
        report=phase_history_report(records,lo,hi,hi+timedelta(seconds=15))
        self.assertIsNone(report["buckets"][0]["branch_sum_mean_w"])
        self.assertEqual(report["buckets"][1]["state"],"full")
        self.assertEqual(report["diagnostics"]["local_rejected_timestamps"]["2"],{"missing_or_duplicate_field":1})
        self.assertEqual(report["diagnostics"]["pair_rejection_events"],{"invalid_local_frame":1})
        # Future part of a selected hour is not a completed bucket.
        self.assertEqual(len(phase_history_report(records,lo,hi,lo+timedelta(minutes=6))["buckets"]),1)

    def test_reused_ct_frame_invalidates_both_times(self):
        lo=datetime(2026,12,12);hi=lo+timedelta(minutes=1)
        records=[]
        for s,fid in ((0,1),(10,2),(20,2),(30,3),(40,4)):
            for k,v in zip(CT_FIELDS,(1,2,3,6)):
                records.append(dict(frame_id=fid,at_utc=lo+timedelta(seconds=s),field_key=k,unit="W",value_decimal=v))
        r=ct_signed_report(records,lo,hi,hi)
        self.assertEqual(r["accepted_frames"],3)
        self.assertEqual(r["rejected_timestamps"],2)
        self.assertEqual(r["supported_seconds"],10)

    def test_secondary_phase_reader_uses_own_exact_batch_suffix(self):
        from standalone.commission_power_fields import definitions
        from standalone.common_load_profile import LOAD_PHASE_FIELDS,LOAD_PHASE_ADDRESSES
        lo=datetime(2026,12,12);hi=lo+timedelta(minutes=5)
        def query(sql,args):
            if "FROM rakurs_decoder_bindings" in sql:
                self.assertIn("b.device_id=2",sql)
                return [dict(field_id=i+1,mapping_revision="a"*64,signal_id=None,
                    start_address=min(d["addresses"]),word_count=len(d["addresses"]),rule_json=d["rule"],
                    field_key=d["field_key"],unit=d["unit"])
                    for i,d in enumerate(d for d in definitions() if d["field_key"] in LOAD_PHASE_FIELDS)]
            self.assertIn("RIGHT(p.poll_uid,3)='_02'",sql)
            self.assertIn("s.device_id=2",sql)
            self.assertIn("p.slave_id=2",sql)
            return [dict(frame_id=1,at_utc=lo,value_decimal=0,poll_uid="v100p_"+"a"*32+"_02")]
        r=grid_evidence_rows(query,"serial",lo,hi,fields=LOAD_PHASE_FIELDS,addresses=LOAD_PHASE_ADDRESSES,word_offsets=(0,6),slot=2)
        self.assertEqual(len(r),4)

    def test_no_evidence_and_true_zero(self):
        lo=datetime(2026,12,12);hi=lo+timedelta(minutes=5)
        hist={"buckets":[{"start":lo,"end":hi,"state":"full","channels":{"load":{"mean_kw":0}}}]}
        r=grid_state_report([],hist,lo,hi,hi)
        self.assertEqual(r["state"],"unavailable")
        self.assertEqual(r["states"]["unknown"]["energy_kwh"],Decimal(0))
        self.assertIsNone(r["states"]["all_low"]["energy_kwh"])


if __name__=="__main__":
    unittest.main()
