"""Domain Blueprints for the legacy RAKURS handlers.

This module owns the remaining legacy domain route table. Parallel, battery,
core and alert routes are registered by their dedicated Blueprints while the
remaining handlers still dispatch through app.py for compatibility.
"""
from flask import Blueprint

DOMAIN_ROUTES = {
    "core": (
        ("/", "index", "GET"),
        ("/deye", "deye_snapshot", "GET"),
        ("/deye/modbus", "deye_modbus_snapshot", "GET"),
        ("/api/v1/catalog", "catalog", "GET"),
        ("/api/v1/status", "status", "GET"),
        ("/api/v1/signals", "signals", "GET"),
        ("/api/v1/latest", "latest", "GET"),
        ("/api/v1/history", "history", "GET"),
    ),
    "battery": (
    ),
    "weather_pv": (
        ("/api/v1/solar/calendar", "solar_calendar", "GET"),
        ("/api/v1/weather/status", "weather_source_status", "GET"),
        ("/api/v1/weather/history", "weather_history", "GET"),
        ("/api/v1/weather/solar", "solar_resource", "GET"),
        ("/api/v1/weather/pv-profile", "pv_engineering_profile", "GET"),
        ("/api/v1/weather/poa", "solar_poa", "GET"),
        ("/api/v1/weather/poa/optimize", "solar_poa_optimize", "GET"),
        ("/api/v1/weather/pv-comparison", "solar_pv_comparison", "GET"),
        ("/api/v1/weather/pv-topology-history", "solar_pv_topology_history", "GET"),
        ("/api/v1/weather/poa/multiyear", "solar_poa_multiyear", "GET"),
        ("/api/v1/weather/poa/compare", "solar_poa_compare", "GET"),
        ("/api/v1/weather/pv-forecast/accuracy", "independent_pv_forecast_accuracy", "GET"),
        ("/api/v1/weather/pv-forecast", "independent_pv_forecast", "GET"),
        ("/api/v1/solar-forecast", "solar_forecast", "GET"),
        ("/api/v1/history/range", "history_range", "GET"),
    ),
    "grid_load": (
        ("/api/v1/load/profile", "load_profile", "GET"),
        ("/api/v1/load/phase-history", "load_phase_history", "GET"),
        ("/api/v1/load/phase-frame", "load_phase_frame", "GET"),
        ("/api/v1/grid/ct-evidence", "grid_ct_evidence", "GET"),
        ("/api/v1/grid/day", "grid_day", "GET"),
        ("/api/v1/energy/profile", "energy_profile", "GET"),
        ("/api/v1/energy/hour-boundaries", "energy_hour_boundaries", "GET"),
        ("/api/v1/energy/balance", "energy_balance", "GET"),
        ("/api/v1/energy/heatmap", "energy_heatmap", "GET"),
        ("/api/v1/energy/hourly", "hourly_balance", "GET"),
        ("/api/v1/energy", "energy", "GET"),
        ("/api/v1/grid/protection-settings", "grid_protection_settings", "GET"),
    ),
    "archive_modbus": (
        ("/api/v1/archive/engineering.csv", "engineering_archive_export", "GET"),
        ("/api/v1/archive/series-coverage", "archive_series_coverage_route", "GET"),
        ("/api/v1/archive/gaps", "archive_gap_report", "GET"),
        ("/api/v1/modbus/extended-day", "modbus_extended_day", "GET"),
        ("/api/v1/device/diagnostics", "device_diagnostics", "GET"),
        ("/api/v1/modbus-fields", "modbus_fields", "GET"),
    ),
}


def _dispatch(name):
    def view(*args, **kwargs):
        from . import app as legacy_app
        return getattr(legacy_app, name)(*args, **kwargs)

    view.__name__ = name
    return view


def register(app):
    for domain, routes in DOMAIN_ROUTES.items():
        blueprint = Blueprint("rakurs_" + domain, __name__)
        for path, endpoint, method in routes:
            blueprint.add_url_rule(
                path,
                endpoint=endpoint,
                view_func=_dispatch(endpoint),
                methods=[method],
            )
        app.register_blueprint(blueprint)
