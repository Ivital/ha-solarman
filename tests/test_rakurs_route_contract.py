"""Freeze the route surface before moving handlers into Blueprints."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "deploy/rakurs/standalone"
EXPECTED_ROUTE_COUNT = 89


def route_inventory():
    rows = []
    for path in sorted(ROOT.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if (
                    not isinstance(decorator, ast.Call)
                    or not isinstance(decorator.func, ast.Attribute)
                    or decorator.func.attr not in {"route", "get", "post", "put", "patch", "delete"}
                    or not isinstance(decorator.func.value, ast.Name)
                    or decorator.func.value.id != "app"
                    or not decorator.args
                    or not isinstance(decorator.args[0], ast.Constant)
                    or not isinstance(decorator.args[0].value, str)
                ):
                    continue
                if decorator.func.attr == "route":
                    methods = ["GET"]
                    for keyword in decorator.keywords:
                        if keyword.arg == "methods" and isinstance(keyword.value, (ast.List, ast.Tuple)):
                            methods = [
                                item.value for item in keyword.value.elts
                                if isinstance(item, ast.Constant) and isinstance(item.value, str)
                            ]
                else:
                    methods = [decorator.func.attr.upper()]
                for method in methods:
                    rows.append((node.name, decorator.args[0].value, method))
    return rows


class RakursRouteContractTest(unittest.TestCase):
    def test_route_inventory_is_frozen_before_blueprint_migration(self):
        rows = route_inventory()
        self.assertEqual(len(rows), EXPECTED_ROUTE_COUNT)
        self.assertEqual(len({(row[1], row[2]) for row in rows}), len(rows))
