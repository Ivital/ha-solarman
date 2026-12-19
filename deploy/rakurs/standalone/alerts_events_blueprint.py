"""Blueprint registration for the alerts/events HTTP surface.

The first migration slice deliberately delegates to the existing handlers.
This keeps SQL, validation, response schemas, and instrumentation unchanged
while moving route ownership out of app.py.
"""
from flask import Blueprint, jsonify

def timeline_rules():
    from .alert_monitor import load_rules
    return jsonify({"rules": list(load_rules().values())})

def alerts():
    from .alert_monitor import public_status
    return jsonify(public_status())

blueprint = Blueprint("alerts_events", __name__)

_LOCAL_HANDLERS = {
    "timeline_rules": timeline_rules,
    "alerts": alerts,
}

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


def _handler(name):
    return _LOCAL_HANDLERS.get(name) or _legacy_handler(name)

for _path, _endpoint in _ROUTES:
    blueprint.add_url_rule(
        _path,
        endpoint=_endpoint,
        view_func=_handler(_endpoint),
        methods=["GET"],
    )


def register(app):
    app.register_blueprint(blueprint)
