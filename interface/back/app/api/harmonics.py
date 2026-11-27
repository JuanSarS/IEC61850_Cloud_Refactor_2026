from flask import Blueprint, current_app, jsonify, request
from urllib3.exceptions import TimeoutError

from app.services.harmonics_service import HarmonicsBusy, IntervalTooLarge

bp = Blueprint("harmonics", __name__, url_prefix="/api/v1/harmonics")


@bp.post("/<mode>")
def harmonics(mode):
    if mode not in {"calculate", "stored"}:
        return jsonify(error="Ruta no disponible."), 404
    if not current_app.config["settings"].influx_ready:
        return jsonify(error="InfluxDB no está configurado."), 503
    if request.content_length is not None and request.content_length > 4096:
        return jsonify(error="Solicitud demasiado grande."), 413
    try:
        return jsonify(current_app.extensions["harmonic_service"].execute(mode, request.get_json(silent=True)))
    except HarmonicsBusy as exc:
        return jsonify(error=str(exc)), 429
    except IntervalTooLarge as exc:
        return jsonify(error=str(exc)), 413
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except TimeoutError:
        return jsonify(error="La consulta a InfluxDB agotó el plazo."), 504
    except Exception as exc:
        current_app.logger.warning("harmonic query failed (%s)", type(exc).__name__)
        return jsonify(error="No se pudo consultar InfluxDB."), 502
