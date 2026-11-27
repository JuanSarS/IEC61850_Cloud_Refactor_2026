import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask
from flask_cors import CORS

from app.api.harmonics import bp as harmonics_bp
from app.services.harmonics_service import HarmonicService
from app.api.health import bp as health_bp
from app.api.metadata import bp as metadata_bp
from app.api.series import bp as series_bp
from app.api.stream import bp as stream_bp
from app.config import Settings
from app.services.influx_service import InfluxService
from app.services.metadata_service import MetadataService
from app.services.series_service import SeriesService


def _load_environment() -> None:
    env_file = os.getenv("APP_ENV_FILE")
    if env_file:
        load_dotenv(env_file)
        return

    # Local runs can load an environment file from interface/back or interface.
    back_dir = Path(__file__).resolve().parents[1]
    load_dotenv(back_dir / ".env")
    load_dotenv(back_dir.parent / ".env")


def create_app() -> Flask:
    _load_environment()

    settings = Settings()

    app = Flask(__name__)
    app.config["settings"] = settings

    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    influx_service = InfluxService(
        url=settings.influx_url,
        token=settings.influx_token,
        org=settings.influx_org,
        bucket=settings.influx_bucket,
        timeout_ms=settings.influx_query_timeout_ms,
    )

    app.extensions["influx_service"] = influx_service
    app.extensions["metadata_service"] = MetadataService(
        influx_service=influx_service,
        cache_ttl_sec=settings.metadata_cache_ttl_sec,
    )
    app.extensions["series_service"] = SeriesService(
        influx_service=influx_service,
        default_max_points=settings.default_max_points,
        max_query_points=settings.max_query_points,
        sample_interval_us=settings.sample_interval_us,
        measure_point_units=settings.measure_point_units,
    )

    CORS(
        app,
        resources={r"/api/*": {"origins": settings.allowed_origins}},
        supports_credentials=False,
    )

    app.extensions["harmonic_service"] = HarmonicService(
        influx_service, settings.measure_point_units, max_ms=settings.harm_analysis_max_ms,
        max_samples=settings.harm_analysis_max_samples,
    )
    app.register_blueprint(harmonics_bp)
    app.register_blueprint(health_bp)
    app.register_blueprint(metadata_bp)
    app.register_blueprint(series_bp)
    app.register_blueprint(stream_bp)

    @app.get("/")
    def index():
        return {
            "service": "cws-time-series-viewer-backend",
            "status": "ok",
            "version": "3.0.0",
        }

    return app
