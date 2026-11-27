import json
import time

from flask import Blueprint, Response, current_app, request, stream_with_context

bp = Blueprint("stream", __name__, url_prefix="/api/v1")


@bp.get("/stream")
def stream_series():
    service = current_app.extensions["series_service"]

    measurement = request.args.get("measurement")
    if not measurement:
        return Response("measurement is required", status=400)

    fields = [field.strip() for field in request.args.get("fields", "").split(",") if field.strip()]
    refresh_ms = int(request.args.get("refresh_ms", "1000"))
    max_points = int(request.args.get("max_points", "5000"))

    payload = {
        "measurement": measurement,
        "fields": fields,
        "start": request.args.get("start", "-5s"),
        "stop": request.args.get("stop", "now()"),
        "mode": request.args.get("mode", "auto"),
        "every": request.args.get("every"),
        "max_points": max_points,
        "filters": {
            key.replace("tag_", "", 1): value
            for key, value in request.args.items()
            if key.startswith("tag_") and value.strip()
        },
    }

    @stream_with_context
    def event_generator():
        while True:
            try:
                data = service.query(payload)
                message = json.dumps(data)
                yield f"event: snapshot\\ndata: {message}\\n\\n"
            except Exception as exc:
                error_message = json.dumps({"error": str(exc)})
                yield f"event: error\\ndata: {error_message}\\n\\n"

            time.sleep(max(refresh_ms, 200) / 1000.0)

    headers = {
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }
    return Response(event_generator(), mimetype="text/event-stream", headers=headers)
