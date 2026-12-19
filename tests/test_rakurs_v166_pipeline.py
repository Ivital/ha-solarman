"""Read-only measurement contract and failure isolation."""
from contextlib import nullcontext, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"rakurs"))
from manual_rakurs_v166_pipeline import measure_handler, monitor_preview


class PipelineTests(unittest.TestCase):
    def test_instrument_only_once_and_restore_on_failure(self):
        from standalone import parallel_blueprint as parallel_routes
        web = SimpleNamespace(g={}, timed_stage=Mock(), telemetry_observations=Mock(return_value={}),
                              app=SimpleNamespace(test_request_context=lambda *a, **kw: nullcontext()))
        original = web.timed_stage
        telemetry = web.telemetry_observations
        response = Mock(status_code=200)
        response.get_json.return_value = {"date":"2026-12-13","sample_state":"available"}
        samples = Mock(return_value=[1,2])
        def handler():
            web.timed_stage("samples", samples)
            web.telemetry_observations()
            return response
        verify = Mock(return_value={"trackers":[1,2,3],"pv_sums":[1,2]})
        with patch.object(parallel_routes,"parallel_anomalies",side_effect=handler), \
             redirect_stdout(StringIO()) as output:
            self.assertTrue(measure_handler(web,verify,"2026-12-13"))
        samples.assert_called_once_with()
        telemetry.assert_called_once_with()
        verify.assert_called_once_with(response.get_json.return_value)
        self.assertIs(web.timed_stage, original)
        self.assertIs(web.telemetry_observations, telemetry)
        self.assertEqual(output.getvalue().count("STAGE_END"),2)
        samples.side_effect=RuntimeError(3024,"private SQL")
        with patch.object(parallel_routes,"parallel_anomalies",side_effect=handler), \
             redirect_stdout(StringIO()) as output, self.assertRaises(RuntimeError):
            measure_handler(web,verify,"2026-12-13")
        self.assertNotIn("private SQL",output.getvalue())
        event=json.loads(output.getvalue().split("STAGE_END ")[-1])
        self.assertEqual((event["stage"],event["errno"]), ("samples",3024))
        self.assertIs(web.timed_stage,original)
        self.assertIs(web.telemetry_observations,telemetry)

    def test_preview_is_read_only_and_missing_evidence_is_review(self):
        state = dict(rules={k:dict(phase="normal") for k in ("mysql","worker","diagnostics","configuration")},
                     pipeline=dict(failed_probes=[],slots=[
                         dict(slot=i,state="fresh",failed_polls=0,missing_fingerprints=0,
                              decoder=dict(state="on_time")) for i in (1,2)]),
                     telemetry_quality=dict(state="available",series=[dict(state="fresh")]))
        monitor = SimpleNamespace(run_once=Mock(return_value=state),write_state=Mock())
        with redirect_stdout(StringIO()):
            self.assertTrue(monitor_preview(monitor))
            monitor.run_once.assert_called_once_with(persist=False)
            state["pipeline"]["slots"][0]["decoder"]["state"]="evidence_missing"
            self.assertFalse(monitor_preview(monitor))
            state["pipeline"]["slots"][0]["decoder"]["state"]="on_time"
            state["rules"]["signal_one"] = {"phase":"unknown"}
            self.assertFalse(monitor_preview(monitor))
