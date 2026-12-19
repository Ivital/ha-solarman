"""Battery-domain Blueprint for small, read-only API handlers."""
from datetime import datetime
from flask import Blueprint, abort, jsonify

blueprint = Blueprint("rakurs_battery_api", __name__)


def battery_engineering_profile():
    from .battery_profile import public_profile
    return jsonify(public_profile())


def battery_paired_day():
    import pymysql
    from .archive_integrity import channel_day
    from . import app as legacy_app
    from flask import request

    try:
        day = datetime.strptime(request.args.get("day", ""), "%Y-%m-%d").date()
        if not 2000 <= day.year <= 2100:
            raise ValueError
    except ValueError:
        abort(400, description="Оберіть добу для статистики АКБ")
    try:
        report = channel_day(
            legacy_app.conn(),
            legacy_app.parallel_registered_devices(),
            day,
            battery=True,
        )
        return jsonify(legacy_app.serialize({"data_source": "mysql", **report}))
    except (pymysql.MySQLError, TimeoutError, ValueError, TypeError, KeyError, ArithmeticError):
        legacy_app.LOGGER.warning("Paired battery day unavailable")
        return jsonify({
            "state": "unavailable",
            "reason": "archive_read_or_budget_unavailable",
        })


def battery_tou_settings():
    from . import app as legacy_app
    return jsonify(legacy_app.serialize(legacy_app.tou_archive_report()))


blueprint.add_url_rule(
    "/api/v1/battery/profile",
    endpoint="battery_engineering_profile",
    view_func=battery_engineering_profile,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/battery/paired-day",
    endpoint="battery_paired_day",
    view_func=battery_paired_day,
    methods=["GET"],
)
blueprint.add_url_rule(
    "/api/v1/battery/tou-settings",
    endpoint="battery_tou_settings",
    view_func=battery_tou_settings,
    methods=["GET"],
)


def register(app):
    app.register_blueprint(blueprint)
