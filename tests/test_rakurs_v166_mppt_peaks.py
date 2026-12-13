"""Lossless replay, including subsecond identity and both signs of P - UI."""
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
import manual_rakurs_v166_mppt_peaks as peaks
from standalone.verified_decode import rule_revision, SOURCE


class PeakTest(unittest.TestCase):
    def fixture(self,peak):
        slot,n,clock,p,u,a,_=peak
        stamp=datetime.fromisoformat("2026-12-13T"+clock)
        self.web=Mock()
        self.web.one.return_value=None
        self.identity={str(i):i for i in (3,4,5,6,7,11)}
        self.frame=dict(status="ok",quality="good",ingest_source="rakurs_full_scan",device_id=slot,
                        serial_number="example",function_code=3,start_address=584,requested_count=125,
                        captured_at_utc=stamp,poll_id=100,frame_id=101,words=[0]*125)
        self.bindings=[]
        self.rows=[]
        for sid,(name,unit,k,word) in enumerate((
                ("power","W",672 if n==1 else 673,int(p)),
                ("voltage","V",676 if n==1 else 678,int(D(u)*10)),
                ("current","A",677 if n==1 else 679,int(D(a)*10))),1):
            rule=dict(mode="numeric",signed=False,scale="1" if sid==1 else "0.1")
            self.frame["words"][k-584]=word
            rev=rule_revision(rule,self.identity,"example",3,k,1)
            self.bindings.append(dict(field_id=k,device_id=slot,rule_json=rule,serial_number="example",
                identity_words_json=self.identity,function_code=3,mapping_revision=rev,start_address=k,
                word_count=1,field_unit=unit,signal_key=f"pv{n}_"+name,signal_id=sid,
                signal_unit={1:"кВт",2:"В",3:"А"}[sid]))
            value=D(word)*D(rule["scale"])
            self.rows.append(dict(field_id=k,sample_stamp=stamp,sample_quality="good",sample_source=SOURCE,
                sample_decimal=value,sample_text=None,sample_words=[word],evidence_frame_id=101,
                evidence_poll_id=100,evidence_revision=rev,evidence_signal_id=sid,
                signal_stamp=stamp,signal_decimal=value/1000 if sid==1 else value,
                signal_quality="good",signal_source=SOURCE))
        self.web.rows.return_value=list(reversed(self.bindings))

    def inspect(self,peak):
        with patch.object(peaks,"stored_rows",return_value=self.rows),patch.object(peaks,"load_frame",
             return_value=(self.frame,self.identity,None,None)),patch.object(peaks,"emit") as emit:
            peaks.inspect(self.web,None,peak)
            return emit.call_args_list

    def test_all_three_reported_peaks(self):
        for peak in peaks.PEAKS:
            self.fixture(peak)
            rows=self.inspect(peak)
            self.assertEqual(rows[0].kwargs["residual_w"],D(peak[-1]))
            self.assertFalse(rows[0].kwargs["physical_verified"])
            self.assertEqual(rows[1].kwargs["after"]["state"],"no_adjacent_sample")

    def test_fail_closed(self):
        peak=peaks.PEAKS[-1]
        for key,value in (("evidence_frame_id",102),("sample_stamp",datetime(2026,12,13)),
                          ("signal_decimal",D(0)),("evidence_poll_id",2),("sample_words",[0])):
            self.fixture(peak)
            self.rows[0][key]=value
            with self.assertRaises(peaks.Review):
                self.inspect(peak)
        self.fixture(peak)
        self.frame["captured_at_utc"]+=timedelta(microseconds=1)
        with self.assertRaisesRegex(peaks.Review,"wrong_wide_frame"):
            self.inspect(peak)
        self.fixture(peak)
        self.bindings[0]["start_address"]=673
        with self.assertRaisesRegex(peaks.Review,"unit_or_address"):
            self.inspect(peak)
        self.fixture(peak)
        with self.assertRaisesRegex(peaks.Review,"reported_peak_mismatch"):
            self.inspect((*peak[:-1],"1646.41"))
