"""Blueprint registration for the alerts/events HTTP surface.

The first migration slice deliberately delegates to the existing handlers.
This keeps SQL, validation, response schemas, and instrumentation unchanged
while moving route ownership out of app.py.
"""
from flask import Blueprint

blueprint = Blueprint("alerts_events", __name__)

_ROUTES = (
    ("/api/v1/alerts/timeline-rules", "timeline_rules"),
    ("/api/v1/alerts", "alerts"),
    ("/api/v1/alerts/incidents", "operational_incidents"),
    ("/api/v1/alerts/channels", "channel_incidents"),
    ("/api/v1/events", "events"),
)


def _legacy_handler(name):
    def dispatch(*args, **kwargs):
        from . import app as legacy_app
        return getattr(legacy_app, name)(*args, **kwargs)

    dispatch.__name__ = name
    dispatch.__doc__ = f"Compatibility dispatch for {name}."
    return dispatch


for _path, _endpoint in _ROUTES:
    blueprint.add_url_rule(
        _path,
        endpoint=_endpoint,
        view_func=_legacy_handler(_endpoint),
        methods=["GET"],
    )


def register(app):
    app.register_blueprint(blueprint)
