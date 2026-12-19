"""Core Blueprint for the standalone RAKURS read-only API.

The handlers use the existing app data helpers so SQL, serialization and
database transport policy remain centralized during the migration.
"""
from flask import Blueprint, jsonify

blueprint = Blueprint("rakurs_core_api", __name__)


def devices():
    from . import app as legacy_app

    result = legacy_app.rows(
        "SELECT device_key,kind,model,commissioned_at_utc "
        "FROM rakurs_devices ORDER BY device_key LIMIT 100"
    )
    return jsonify({
        "data_source": "mysql",
        "devices": legacy_app.serialize(result),
    })


def batches():
    from . import app as legacy_app

    result = legacy_app.rows(
        "SELECT b.started_at_utc,b.finished_at_utc,b.received_count,"
        "b.accepted_count,b.rejected_count,b.status,b.error_code,d.device_key "
        "FROM rakurs_ingest_batches AS b "
        "JOIN rakurs_devices AS d ON d.id=b.device_id "
        "ORDER BY b.started_at_utc DESC LIMIT 50"
    )
    return jsonify({
        "data_source": "mysql",
        "batches": legacy_app.serialize(result),
    })


blueprint.add_url_rule(
    "/api/v1/devices",
    endpoint="devices",
    view_func=devices,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/batches",
    endpoint="batches",
    view_func=batches,
    methods=["GET"],
)


def register(app):
    app.register_blueprint(blueprint)
