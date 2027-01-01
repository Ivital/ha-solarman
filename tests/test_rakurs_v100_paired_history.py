"""Physical historical batch coordinates and explicit gaps."""
from datetime import timedelta
import copy
import json
from collections import defaultdict
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import paired_history as ph
from test_rakurs_v100_wide_snapshot import fixture

def pack_raw(rows):
    groups=defaultdict(list)
    for row in rows:
        groups[row["frame_id"]].append([
            row[k].isoformat(" ") if k=="observed_at_utc" and row[k] is not None else row[k]
            for k in ph.RAW_COLUMNS])
    return [{"frame_id":fid,"word_count":len(words),"words_json":json.dumps(words)}
            for fid,words in groups.items()]


class PairedHistoryTest(unittest.TestCase):
    def test_v118_packed_transport_is_lossless(self):
        for wide in (False,True):
            d,b,f,r,e,now=fixture(wide)
            ids={x["frame_id"] for x in f}
            decoded=ph.unpack_raw_groups(pack_raw(r),ids,len(r))
            sort=lambda rows:sorted(rows,key=lambda x:(x["frame_id"],x["register_address"]))
            self.assertEqual(sort(decoded),sort(r))
            self.assertEqual(ph.project(d,b,f,decoded,e,now-timedelta(minutes=1),now),
                             ph.project(d,b,f,r,e,now-timedelta(minutes=1),now))
            broken=copy.deepcopy(r)
            broken[0]["poll_id"]+=100
            decoded=ph.unpack_raw_groups(pack_raw(broken),ids,len(r))
            self.assertEqual(ph.project(d,b,f,decoded,e,now-timedelta(minutes=1),now)["state"],
                             "wire_verification_failed")
            with self.assertRaises(ValueError):
                ph.unpack_raw_groups(pack_raw(r+[r[0]]),ids,len(r))
            self.assertEqual(len(ph.unpack_raw_groups(pack_raw(r[1:]),ids,len(r))),len(r)-1)
            bad=pack_raw(r)
            bad[0]["word_count"]+=1
            with self.assertRaises(ValueError):
                ph.unpack_raw_groups(bad,ids,len(r)+1)

    def test_both_layouts_historical_times_preserved(self):
        for wide in (False,True):
            d,b,f,r,e,now=fixture(wide)
            lo=now-timedelta(days=1)
            point=ph.project(d,b,f,r,e,lo,now)
            self.assertEqual(point["state"],"available")
            self.assertEqual(point["at"],f[0]["captured_at_utc"])
            self.assertEqual(point["last_at"],f[-1]["captured_at_utc"])
            self.assertFalse(point["aggregation_verified"])
            self.assertEqual(point["devices"][1]["channels"]["battery_soc"]["observed_at_utc"],f[1]["captured_at_utc"])
            self.assertEqual(point["totals"]["pv_power"],3)
            self.assertEqual(point["bms_current"]["value"],40)

    def test_master_gen_optional_without_losing_core_history(self):
        for wide in (False,True):
            d,b,f,r,e,now=fixture(wide)
            lo=now-timedelta(minutes=1)
            master=f[0 if wide else 4]
            slave=f[1 if wide else 5]
            for frame,val in ((master,1234),(slave,9999)):
                e.append(dict(frame_id=frame["frame_id"],poll_id=frame["poll_id"],
                              device_id=frame["device_id"],observed_at_utc=frame["captured_at_utc"],
                              mapping_revision="b"*64,field_key="p3_0219",unit="W",
                              value_decimal=val,quality="good",ingest_source=ph.ps.DECODER,signal_key=None))
            p=ph.project(d,b,f,r,e,lo,now)
            self.assertEqual(p["generator_power_master"]["value"],1234)
            self.assertEqual(p["generator_power_master"]["frame_id"],master["frame_id"])
            missing=[x for x in e if not (x["field_key"]=="p3_0219" and x["device_id"]==1)]
            p=ph.project(d,b,f,r,missing,lo,now)
            self.assertEqual(p["state"],"available")
            self.assertIsNone(p["generator_power_master"])

    def test_inverter_losses_optional_per_device(self):
        for wide in (False,True):
            d,b,f,r,e,now=fixture(wide)
            lo=now-timedelta(minutes=1)
            for frame,val in ((f[0],166),(f[1],151)):
                e.append(dict(frame_id=frame["frame_id"],poll_id=frame["poll_id"],
                              device_id=frame["device_id"],observed_at_utc=frame["captured_at_utc"],
                              mapping_revision="b"*64,field_key="p3_0195",unit="W",
                              value_decimal=val,quality="good",ingest_source=ph.ps.DECODER,signal_key=None))
            p=ph.project(d,b,f,r,e,lo,now)
            self.assertEqual([x["value"] for x in p["inverter_losses"]],[166,151])
            missing=[x for x in e if not (x["field_key"]=="p3_0195" and x["device_id"]==2)]
            p=ph.project(d,b,f,r,missing,lo,now)
            self.assertEqual(p["state"],"available")
            self.assertIsNone(p["inverter_losses"][1])

    def test_boundary_and_missing_evidence_are_explicit_gaps(self):
        d,b,f,r,e,now=fixture(True)
        self.assertEqual(ph.project(d,b,f,r,e,f[1]["captured_at_utc"],now)["state"],"boundary_incomplete")
        for key in ("p3_0155","p3_0220","p3_0184"):
            missing=[x for x in e if not (x["field_key"]==key and x["device_id"]==2)]
            point=ph.project(d,b,f,r,missing,now-timedelta(minutes=1),now)
            self.assertNotEqual(point["state"],"available")
            self.assertIsNone(point["totals"])

    def test_crc_and_duplicate_evidence_rejected(self):
        d,b,f,r,e,now=fixture(True)
        f[0]["response_bytes"]=f[0]["response_bytes"][:-1]+bytes([f[0]["response_bytes"][-1]^1])
        point=ph.project(d,b,f,r,e,now-timedelta(minutes=1),now)
        self.assertEqual(point["state"],"wire_verification_failed")
        d,b,f,r,e,now=fixture(True)
        point=ph.project(d,b,f,r,e+[e[0]],now-timedelta(minutes=1),now)
        self.assertEqual(point["state"],"duplicate_field_evidence")

    def test_bulk_query_retains_incomplete_new_batch(self):
        d,b,f,r,e,now=fixture(True)
        incomplete="v100p_"+"c"*32
        partial=dict(f[0],poll_uid=incomplete+"_01",frame_id=99,poll_id=99,
                     captured_at_utc=now-timedelta(milliseconds=100))
        discovered=[dict(poll_uid=x["poll_uid"],observed_at_utc=x["captured_at_utc"]) for x in f+[partial]]
        replies=iter([discovered,f+[partial],pack_raw(r),e])
        calls=[]
        def query(sql,args):
            calls.append((sql,args))
            return next(replies)
        result=ph.load_points(query,d,now-timedelta(minutes=10),now)
        self.assertEqual(result["complete_points"],1)
        self.assertEqual(result["excluded_batches"],1)
        self.assertEqual([p["state"] for p in result["points"]],["available","incomplete_batch"])
        self.assertEqual(len(calls),4)
        self.assertIn("FORCE INDEX (ix_modbus_poll_device_time)",calls[0][0])
        self.assertEqual(calls[0][1][:2],(1,2))
        self.assertIn("JSON_ARRAYAGG(JSON_ARRAY(",calls[2][0])
        self.assertIn("AS raw_words GROUP BY frame_id",calls[2][0])
        self.assertIn("FORCE INDEX (fk_decoder_evidence_frame)",calls[3][0])
        self.assertIn("STRAIGHT_JOIN rakurs_decoder_bindings",calls[3][0])

    def test_empty_and_oversized_windows(self):
        d,b,f,r,e,now=fixture(True)
        report=ph.load_points(lambda *a:[],d,now-timedelta(minutes=10),now)
        self.assertEqual(report["points"],[])
        self.assertEqual(report["state"],"unavailable")
        with self.assertRaises(ValueError):
            ph.load_points(lambda *a:[],d,now-timedelta(minutes=11),now)

    def test_bounds_and_bad_uid_fail_closed(self):
        d,b,f,r,e,now=fixture(True)
        with self.assertRaises(ValueError):
            ph.load_points(lambda *a:[{"poll_uid":"v100p_bad","observed_at_utc":now}],d,now-timedelta(minutes=1),now)
        with self.assertRaises(ValueError):
            ph.load_points(lambda *a:[{}]*(ph.MAX_BATCHES*8+1),d,now-timedelta(minutes=1),now)

if __name__=="__main__":
    unittest.main(verbosity=2)
