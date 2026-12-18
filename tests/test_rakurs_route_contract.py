"""Freeze the runtime route surface during Blueprint migration."""
import unittest

from deploy.rakurs.standalone.app import app

EXPECTED_ROUTE_COUNT = 98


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
