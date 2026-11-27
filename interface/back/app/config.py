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
        self.influx_query_timeout_ms = _to_int(os.getenv("INFLUX_QUERY_TIMEOUT_MS", "15000"), 15000)

        self.default_max_points = _to_int(os.getenv("DEFAULT_MAX_POINTS", "5000"), 5000)
        self.max_query_points = _to_int(os.getenv("MAX_QUERY_POINTS", "50000"), 50000)
        self.sample_interval_us = _to_int(os.getenv("SAMPLE_INTERVAL_US", "208"), 208)
        self.metadata_cache_ttl_sec = _to_int(os.getenv("METADATA_CACHE_TTL_SEC", "20"), 20)

        raw_origins = os.getenv("ALLOWED_ORIGINS", "http://localhost:8080,http://127.0.0.1:8080")
        self.allowed_origins = [origin.strip() for origin in raw_origins.split(",") if origin.strip()]

    @property
    def influx_ready(self) -> bool:
        return all([self.influx_url, self.influx_token, self.influx_org, self.influx_bucket])
