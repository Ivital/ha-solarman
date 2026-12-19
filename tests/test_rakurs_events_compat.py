"""Compatibility contract for the legacy events handler entry point."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "rakurs"))
from standalone import alerts_events_blueprint, app as app_module


class EventsCompatibilityTests(unittest.TestCase):
    def test_events_delegate_preserves_arguments_and_return_value(self):
        expected = object()
        with patch.object(
            alerts_events_blueprint,
            "events",
            return_value=expected,
        ) as handler:
            actual = app_module.events("event-filter", limit=17)

        self.assertIs(actual, expected)
        handler.assert_called_once_with("event-filter", limit=17)
