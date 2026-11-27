from flask import Blueprint, current_app, jsonify

bp = Blueprint("health", __name__)


@bp.get("/health")
@bp.get("/api/v1/health")
def healthcheck():
    influx_service = current_app.extensions["influx_service"]
    influx_ok = False
    try:
        influx_ok = influx_service.ping()
    except Exception:
        influx_ok = False

    status_code = 200 if influx_ok else 503
    return (
        jsonify(
            {
                "status": "ok" if influx_ok else "degraded",
                "influx": "up" if influx_ok else "down",
                "bucket": influx_service.bucket,
                "org": influx_service.org,
            }
        ),
        status_code,
    )
