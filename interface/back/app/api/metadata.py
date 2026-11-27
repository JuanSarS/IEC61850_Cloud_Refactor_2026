from flask import Blueprint, current_app, jsonify, request

bp = Blueprint("metadata", __name__, url_prefix="/api/v1/meta")


def _missing_influx_settings(settings):
    missing = []
    if not settings.influx_url:
        missing.append("INFLUX_URL")
    if not settings.influx_token:
        missing.append("INFLUX_TOKEN")
    if not settings.influx_org:
        missing.append("INFLUX_ORG")
    if not settings.influx_bucket:
        missing.append("INFLUX_BUCKET")
    return missing


@bp.get("/schema")
def schema_metadata():
    settings = current_app.config["settings"]
    if not settings.influx_ready:
        return (
            jsonify(
                {
                    "error": "InfluxDB is not configured",
                    "missing": _missing_influx_settings(settings),
                }
            ),
            503,
        )

    metadata_service = current_app.extensions["metadata_service"]
    force_refresh = request.args.get("refresh", "false").lower() == "true"
    try:
        schema = metadata_service.get_schema(force_refresh=force_refresh)
        return jsonify(schema)
    except Exception as exc:
        current_app.logger.exception("Failed to load schema metadata")
        return jsonify({"error": "Failed to query InfluxDB", "detail": str(exc)}), 502


@bp.get("/measure-points")
def measure_points():
    settings = current_app.config["settings"]
    if not settings.influx_ready:
        return (
            jsonify(
                {
                    "error": "InfluxDB is not configured",
                    "missing": _missing_influx_settings(settings),
                }
            ),
            503,
        )

    metadata_service = current_app.extensions["metadata_service"]
    try:
        values = metadata_service.get_measure_points()
        return jsonify({"measure_points": values})
    except Exception as exc:
        current_app.logger.exception("Failed to load measure points")
        return jsonify({"error": "Failed to query InfluxDB", "detail": str(exc)}), 502
