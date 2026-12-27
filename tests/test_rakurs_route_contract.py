"""Freeze the runtime route surface during Blueprint migration."""
import ast
import importlib
from pathlib import Path
import unittest
from unittest.mock import patch

from deploy.rakurs.standalone import app as app_module
from deploy.rakurs.standalone.app import app

EXPECTED_ROUTE_COUNT = 100  # +GET /api/v1/weather/forecast-archive
DOMAIN_MODULES = (
    "alerts_events", "archive_modbus", "battery", "core", "grid_load",
    "parallel", "weather_pv",
)
EXPECTED_DOMAIN_ROUTE_COUNT = 81


def domain_module(name):
    return importlib.import_module(f"deploy.rakurs.standalone.{name}_blueprint")


class RakursRouteContractTest(unittest.TestCase):
    def test_runtime_route_inventory_is_frozen(self):
        rows = []
        for rule in app.url_map.iter_rules():
            if rule.endpoint == "static":
                continue
            for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
                rows.append((rule.rule, method))
        self.assertEqual(len(rows), EXPECTED_ROUTE_COUNT)
        self.assertEqual(len(set(rows)), len(rows))

    def test_domain_routes_use_their_own_handler_functions(self):
        owners = {module.blueprint.name: module for module in map(domain_module, DOMAIN_MODULES)}
        self.assertEqual(len(owners), len(DOMAIN_MODULES))
        count = 0
        for rule in app.url_map.iter_rules():
            owner, separator, handler = rule.endpoint.partition(".")
            if not separator or owner not in owners:
                continue
            with self.subTest(endpoint=rule.endpoint):
                self.assertIs(app.view_functions[rule.endpoint], getattr(owners[owner], handler))
            count += 1
        self.assertEqual(count, EXPECTED_DOMAIN_ROUTE_COUNT)

    def test_domain_modules_have_no_wildcard_imports_or_global_sync(self):
        for name in DOMAIN_MODULES:
            module = domain_module(name)
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            with self.subTest(module=name):
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom):
                        self.assertNotIn("*", (alias.name for alias in node.names))
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                        self.assertNotEqual(node.func.id, "globals")

    def test_app_module_has_no_legacy_route_delegates(self):
        tree = ast.parse(Path(app_module.__file__).read_text(encoding="utf-8"))
        route_handlers = {
            rule.endpoint.rsplit(".", 1)[-1]
            for rule in app.url_map.iter_rules()
            if rule.endpoint.split(".", 1)[0] in {
                module.blueprint.name for module in map(domain_module, DOMAIN_MODULES)
            }
        }
        app_functions = {
            node.name for node in tree.body if isinstance(node, ast.FunctionDef)
        }
        self.assertEqual(route_handlers & app_functions, set())

    def test_direct_route_reads_current_helpers_without_mutating_module(self):
        module = domain_module("parallel")
        before = vars(module).copy()
        for devices in ([{"id": 1}], [{"id": 2}]):
            with app.test_request_context("/api/v1/parallel/topology"):
                with patch.object(app_module, "parallel_registered_devices", return_value=devices):
                    with patch.object(app_module, "describe_topology", return_value={"devices": devices}) as describe:
                        response = module.parallel_topology()
                self.assertEqual(response.get_json()["devices"], devices)
                describe.assert_called_once_with(devices)
        self.assertEqual(set(vars(module)), set(before))
        for name, original in before.items():
            self.assertIs(vars(module)[name], original)


    def test_selected_phase_vector_is_read_only_and_validates_source(self):
        from werkzeug.exceptions import BadRequest
        from datetime import datetime
        module=domain_module("grid_load")
        endpoint=[r for r in app.url_map.iter_rules() if r.rule=="/api/v1/grid/phase-vector"]
        self.assertEqual(len(endpoint),1)
        self.assertEqual(endpoint[0].methods-{"OPTIONS","HEAD"},{"GET"})
        self.assertIs(app.view_functions[endpoint[0].endpoint],module.grid_phase_vector)
        bad=[
            "slot=2&scope=grid&at=2026-01-01T00:00:00Z&frame=5",
            "slot=1&scope=grid&at=2026-01-01T00:00:00Z&frame=0",
            "slot=1&scope=grid&at=2026-01-01T00:00:00Z&frame=5&frame=6",
            "slot=1&scope=ups&at=2026-01-01T00:00:00Z&frame=5",
            "slot=1&scope=grid&at=2026-01-01T00:00:00&frame=5",
        ]
        with patch.object(app_module,"conn") as conn:
            for query in bad:
                with self.subTest(query=query), app.test_request_context("/api/v1/grid/phase-vector?"+query):
                    with self.assertRaises(BadRequest):
                        module.grid_phase_vector()
            conn.assert_not_called()
        with app.test_request_context("/api/v1/grid/phase-vector?slot=2&scope=output&at=2026-01-01T00:00:00.123456Z&frame=55"):
            with patch.object(app_module,"conn",return_value="db"), \
                 patch.object(app_module,"parallel_registered_devices",return_value=[{"id":2}]), \
                 patch("deploy.rakurs.standalone.archive_integrity.selected_phase_vector",return_value={"state":"available"}) as read:
                self.assertEqual(module.grid_phase_vector().get_json(),{"state":"available"})
                read.assert_called_once_with("db",[{"id":2}],2,"output",datetime(2026,1,1,0,0,0,123456),55)
