from flask import Blueprint, current_app, jsonify, request

bp = Blueprint("series", __name__, url_prefix="/api/v1/series")


def _bad_request(message: str):
    return jsonify({"error": message}), 400


@bp.route("/query", methods=["GET", "POST"])
def query_series():
    service = current_app.extensions["series_service"]

    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
    else:
        fields = request.args.get("fields", "")
        payload = {
            "measurement": request.args.get("measurement"),
            "fields": [field.strip() for field in fields.split(",") if field.strip()],
            "start": request.args.get("start"),
            "stop": request.args.get("stop"),
            "mode": request.args.get("mode", "auto"),
            "every": request.args.get("every"),
            "max_points": request.args.get("max_points"),
            "filters": {
                key.replace("tag_", "", 1): value
                for key, value in request.args.items()
                if key.startswith("tag_") and value.strip()
            },
        }

    try:
        result = service.query(payload)
        return jsonify(result)
    except ValueError as exc:
        return _bad_request(str(exc))
    except Exception as exc:
        current_app.logger.exception("query_series_failed")
        return jsonify({"error": "query execution failed", "detail": str(exc)}), 500
