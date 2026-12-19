"""V173 compare: explicit raw, storage, revision, and dashboard contracts."""
import importlib.util
from pathlib import Path
from decimal import Decimal as D
from datetime import datetime
import sys
import unittest
from unittest.mock import patch
root=Path(__file__).resolve().parents[1]/"deploy/rakurs"
sys.path.insert(0,str(root))
spec=importlib.util.spec_from_file_location("g7_evidence",root/"standalone/ops/accept_v173_wide_cycle.py")
g=importlib.util.module_from_spec(spec);spec.loader.exec_module(g)

class WideCycleEvidenceTest(unittest.TestCase):
    def setUp(self):
        t=datetime(2026,12,12,20,11)
        self.b={"signal_id":1,"field_unit":"W","signal_unit":"kW"}
        self.f={"frame_id":5,"poll_id":8,"captured_at_utc":t}
        self.d={"state":"good","words":[2300],"value_decimal":D(2300),"value_text":None,"mapping_revision":"a"*64}
        self.s={"sample_stamp":t,"sample_quality":"good","sample_source":g.DECODER,
                "sample_decimal":D(2300),"sample_text":None,"sample_words":"[2300]",
                "evidence_frame_id":5,"evidence_poll_id":8,"evidence_revision":"a"*64,
                "evidence_signal_id":1,"signal_stamp":t,"signal_decimal":D("2.3"),
                "signal_quality":"good","signal_source":g.DECODER}
    def compare(self):
        return g.compare(self.b,self.f,self.d,self.s)[0]
    def test_exact_match_and_zero(self):
        self.assertEqual(self.compare(),"PASS")
        self.d.update(words=[0],value_decimal=D(0))
        self.s.update(sample_decimal=D(0),sample_words="[0]",signal_decimal=D(0))
        self.assertEqual(self.compare(),"PASS")
    def test_missing_and_invalid_not_pass(self):
        self.s["sample_stamp"]=None
        self.assertEqual(self.compare(),"PARTIAL")
        self.assertEqual(g.compare(self.b,self.f,None,self.s)[0],"PARTIAL")
        self.s={};self.d["state"]="sentinel"
        self.assertEqual(self.compare(),"PARTIAL")
    def test_provenance_and_value_mismatch(self):
        for key,value in (("evidence_frame_id",6),("evidence_revision","b"*64),("sample_words","[2301]"),
                          ("sample_decimal",D(0)),("signal_decimal",D(0)),("signal_source","legacy")):
            original=self.s[key];self.s[key]=value
            self.assertEqual(self.compare(),"FAIL",key)
            self.s[key]=original
    def test_sentinel_cannot_publish_good(self):
        self.d["state"]="sentinel"
        self.assertEqual(self.compare(),"FAIL")
class WideReviewEndpointTest(unittest.TestCase):
    def test_read_only_roles_and_explicit_archive_scope(self):
        from standalone import app as m,paired_snapshot as pair, parallel_blueprint as parallel_routes
        from flask import g
        uid="v100p_"+"a"*32+"_04"
        for query,role,status in (("",None,403),("","unknown",403),
                                  ("?cycle=bad","admin",400),("?cycle=bad","viewer",400),
                                  ("?device=other","viewer",400),("?cycle=" + uid+"&cycle="+uid,"admin",400)):
            with m.app.test_request_context("/api/v1/parallel/wide-review"+query):
                if role is not None:
                    g.rakurs_user={"role":role}
                with patch.object(pair,"wide_cycle_report") as read:
                    with self.assertRaises(Exception) as error:
                        parallel_routes.parallel_wide_review()
                    self.assertEqual(error.exception.code,status)
                    read.assert_not_called()
        for role in ("viewer","admin"):
            for query,cycle,archived in (("",None,False),("?cycle="+uid,uid,True)):
                with m.app.test_request_context("/api/v1/parallel/wide-review"+query):
                    g.rakurs_user={"role":role}
                    with patch.object(pair,"wide_cycle_report",return_value={"state":"PARTIAL","reason":"no_cycle"}) as read:
                        result=parallel_routes.parallel_wide_review().get_json()
                    self.assertEqual(result["state"],"PARTIAL")
                    read.assert_called_once_with(m,cycle,archived=archived)

    def test_missing_archive_is_not_a_live_claim(self):
        from standalone import app as m,paired_snapshot as pair, parallel_blueprint as parallel_routes
        from unittest.mock import MagicMock
        cursor=MagicMock()
        cursor.fetchone.return_value={"limit_ms":0}
        db=MagicMock()
        db.cursor.return_value.__enter__.return_value=cursor
        now=datetime(2026,12,13)
        with patch.object(m,"conn",return_value=db),patch.object(m,"one",side_effect=[{"utc":now},None]), \
             patch.object(m,"parallel_registered_devices",return_value=[]),patch.object(pair,"physical_pair",return_value={1:{},2:{}}), \
             patch.object(pair,"load_paired_snapshot") as live:
            result=pair.wide_cycle_report(m,"v100p_"+"a"*32+"_04",archived=True)
        self.assertEqual(result["reason"],"archive_cycle_not_found_or_incomplete")
        live.assert_not_called()
        db.rollback.assert_called_once()
        cursor.execute.assert_called_with("SET SESSION MAX_EXECUTION_TIME=%s",(0,))

if __name__=="__main__":unittest.main()
