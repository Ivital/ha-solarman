"""One isolated monitor evaluation and one read of the installed diagnostics handler."""
import importlib.util
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from zoneinfo import ZoneInfo


def emit(label, **values):
    print(label, json.dumps(values, ensure_ascii=False), flush=True)


def failure(exc):
    return dict(error=type(exc).__name__,
                errno=exc.args[0] if exc.args and type(exc.args[0]) is int else None)


def monitor_preview(monitor):
    started = perf_counter()
    emit("MONITOR_BEGIN", persist=False)
    with patch.object(monitor, "write_state", side_effect=AssertionError("write forbidden")) as write:
        state = monitor.run_once(persist=False)
        write.assert_not_called()
    phases = {key: v["phase"] for key,v in state["rules"].items()}
    thresholds = Counter(v for k,v in phases.items() if k.startswith("signal_"))
    cadence = state["telemetry_quality"]
    series = Counter(s["state"] for s in cadence.get("series", []))
    pipeline = state["pipeline"]
    emit("PIPELINE", **pipeline)
    emit("MONITOR_PREVIEW", elapsed_ms=round((perf_counter()-started)*1000),
         infrastructure={k:phases[k] for k in ("mysql","worker","diagnostics","configuration")},
         threshold_rules=sum(thresholds.values()), threshold_phases=thresholds,
         cadence=cadence["state"], series=series, persisted=False)
    return (not pipeline["failed_probes"] and all(
        phases[k]=="normal" for k in ("mysql","worker","diagnostics","configuration"))
        and not thresholds["unknown"] and cadence["state"]=="available"
        and bool(series) and set(series)=={"fresh"}
        and {s["slot"] for s in pipeline["slots"]}=={1,2}
        and all(s["state"]=="fresh" and not s["failed_polls"] and not s["missing_fingerprints"]
                and s["decoder"]["state"]=="on_time" for s in pipeline["slots"]))


def measure_handler(web, verify, day):
    from standalone import parallel_blueprint as parallel_routes
    # No network or login. Each wrapped loader runs exactly once per original call.
    query = {"date": day, "alignment":"bounded-v1", "diagnostics":"context-v1"}
    telemetry = web.telemetry_observations
    def timed(name, loader, *args, **kwargs):
        emit("STAGE_BEGIN", stage=name)
        t = perf_counter()
        before = web.g.get("db_read_ms", 0)
        count = web.g.get("db_read_count", 0)
        details = {}
        try:
            result = loader(*args, **kwargs)
            if isinstance(result, list):
                details["rows"] = len(result)
            return result
        except Exception as exc:
            details = failure(exc)
            raise
        finally:
            emit("STAGE_END", stage=name, elapsed_ms=round((perf_counter()-t)*1000),
                 db_read_ms=round(web.g.get("db_read_ms",0)-before),
                 reads=web.g.get("db_read_count",0)-count, **details)
    with web.app.test_request_context("/api/v1/parallel/anomalies",query_string=query), \
         patch.object(web, "timed_stage", timed), \
         patch.object(web, "telemetry_observations", lambda: timed("telemetry",telemetry)):
        start = perf_counter()
        response = parallel_routes.parallel_anomalies()
        ms = round((perf_counter()-start)*1000)
        report = response.get_json()
        emit("HANDLER", date=day, http=response.status_code, elapsed_ms=ms,
             db_read_ms=round(web.g.get("db_read_ms",0)), db_connect_ms=round(web.g.get("db_connect_ms",0)),
             sample_state=report.get("sample_state"), client_budget_ms=15000, browser_verified=False)
        if response.status_code != 200 or report.get("date") != day:
            return False
        screen = verify(report)
        emit("DIAGNOSTICS_DATA", trackers=len(screen["trackers"]), sums=len(screen["pv_sums"]),
             physical_verified=False)
        return ms < 15000


def main():
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = ["/opt/rakurs", str(root/"tests")]
    from standalone import app as web, parallel_blueprint as parallel_routes
    from manual_rakurs_v173_pv_screen import verify
    spec = importlib.util.spec_from_file_location("standalone.preview_monitor",
        root/"deploy/rakurs/standalone/alert_monitor.py")
    monitor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(monitor)
    day = datetime.now(ZoneInfo("Europe/Kyiv")).date().isoformat()
    results = {}
    for name,call in (("pipeline",lambda:monitor_preview(monitor)),
                      ("diagnostics",lambda:measure_handler(web,verify,day))):
        try:
            results[name] = "OK" if call() else "REVIEW_REQUIRED"
        except Exception as exc:
            emit("PROBE_ERROR", probe=name, **failure(exc))
            results[name] = "INCOMPLETE"
    emit("READ_ONLY_SUMMARY", **results, deployed=False, G7="OPEN")
    return 0 if set(results.values())=={"OK"} else 2


if __name__=="__main__":
    sys.exit(main())
