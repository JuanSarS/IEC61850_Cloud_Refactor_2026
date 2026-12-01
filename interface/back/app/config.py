import json
import os


def _to_int(value: str, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


class Settings:
    def __init__(self) -> None:
        self.app_host = os.getenv("APP_HOST", "0.0.0.0")
        self.app_port = _to_int(os.getenv("APP_PORT", "5050"), 5050)
        self.log_level = os.getenv("LOG_LEVEL", "INFO").upper()

        self.influx_url = os.getenv("INFLUX_URL", "")
        self.influx_token = os.getenv("INFLUX_TOKEN", "")
        self.influx_org = os.getenv("INFLUX_ORG", "")
        self.influx_bucket = os.getenv("INFLUX_BUCKET", "metrics")
        self.influx_query_timeout_ms = _to_int(os.getenv("INFLUX_QUERY_TIMEOUT_MS", "45000"), 45000)

        self.default_max_points = _to_int(os.getenv("DEFAULT_MAX_POINTS", "5000"), 5000)
        self.max_query_points = _to_int(os.getenv("MAX_QUERY_POINTS", "200000"), 200000)
        self.sample_interval_us = _to_int(os.getenv("SAMPLE_INTERVAL_US", "208"), 208)
        self.metadata_cache_ttl_sec = _to_int(os.getenv("METADATA_CACHE_TTL_SEC", "20"), 20)

        self.harm_analysis_max_ms = _to_int(os.getenv("HARM_ANALYSIS_MAX_MS", "2000"), 2000)
        self.harm_analysis_max_samples = _to_int(os.getenv("HARM_ANALYSIS_MAX_SAMPLES", "12000"), 12000)
        self.measure_point_units = {
            point: {"voltages": "V", "currents": "A"}
            for point in ("MOCK_GE_MU_4800", "MU01_MU01", "COMTRADE_REF_BASE_LOC_AG99")
        }
        configured_units = json.loads(os.getenv("MEASURE_POINT_UNITS_JSON", "{}"))
        if not isinstance(configured_units, dict):
            raise ValueError("MEASURE_POINT_UNITS_JSON must be a JSON object")
        for point, units in configured_units.items():
            if not isinstance(units, dict) or any(
                key not in ("voltages", "currents") or unit not in
                (("V", "kV") if key == "voltages" else ("A", "kA")) for key, unit in units.items()
            ):
                raise ValueError("Invalid MeasurePoint units")
            self.measure_point_units[point] = units

        raw_origins = os.getenv("ALLOWED_ORIGINS", "http://localhost:8080,http://127.0.0.1:8080")
        self.allowed_origins = [origin.strip() for origin in raw_origins.split(",") if origin.strip()]

    @property
    def influx_ready(self) -> bool:
        return all([self.influx_url, self.influx_token, self.influx_org, self.influx_bucket])
