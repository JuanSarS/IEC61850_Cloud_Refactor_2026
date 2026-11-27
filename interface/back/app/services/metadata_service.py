import time
from typing import Dict, List

from app.schema import DEFAULT_VIEWS, PROJECT_SCHEMA
from app.utils.flux_utils import escape_flux_string


class MetadataService:
    def __init__(self, influx_service, cache_ttl_sec: int) -> None:
        self.influx_service = influx_service
        self.cache_ttl_sec = max(120, cache_ttl_sec)
        self._cache = None
        self._cache_at = 0.0

    def _query_values(self, flux: str) -> List[str]:
        values = []
        seen = set()
        for record in self.influx_service.query_stream(flux):
            value = record.values.get("_value")
            if value is None:
                continue
            text = str(value)
            if text in seen:
                continue
            seen.add(text)
            values.append(text)
        return sorted(values)

    def _fetch_field_keys(self, measurement: str) -> List[str]:
        safe_measurement = escape_flux_string(measurement)
        flux = (
            'import "influxdata/influxdb/schema"\n'
            f'schema.fieldKeys(bucket: "{escape_flux_string(self.influx_service.bucket)}", '
            f'predicate: (r) => r._measurement == "{safe_measurement}", start: -10m)'
        )
        return self._query_values(flux)

    def _fetch_tag_values(self, measurement: str, tag: str) -> List[str]:
        safe_measurement = escape_flux_string(measurement)
        safe_tag = escape_flux_string(tag)
        flux = (
            'import "influxdata/influxdb/schema"\n'
            f'schema.tagValues(bucket: "{escape_flux_string(self.influx_service.bucket)}", '
            f'tag: "{safe_tag}", predicate: (r) => r._measurement == "{safe_measurement}", start: -10m)'
        )
        return self._query_values(flux)

    def get_schema(self, force_refresh: bool = False) -> Dict:
        now = time.time()
        if self._cache and not force_refresh and (now - self._cache_at) < self.cache_ttl_sec:
            return self._cache

        measurements = {}
        for name, schema_def in PROJECT_SCHEMA.items():
            dynamic_tag_values = {}
            for tag in schema_def["tags"]:
                dynamic_tag_values[tag] = self._fetch_tag_values(name, tag)

            measurements[name] = {
                "expected_tags": schema_def["tags"],
                "expected_fields": schema_def["fields"],
                "discovered_fields": self._fetch_field_keys(name),
                "discovered_tag_values": dynamic_tag_values,
                "default_view": DEFAULT_VIEWS.get(name, {}),
            }

        schema = {
            "bucket": self.influx_service.bucket,
            "org": self.influx_service.org,
            "measurements": measurements,
            "generated_at_epoch_ms": int(now * 1000),
        }
        self._cache = schema
        self._cache_at = now
        return schema

    def get_measure_points(self) -> List[str]:
        schema = self.get_schema()
        points = set()
        for _, definition in schema["measurements"].items():
            values = definition["discovered_tag_values"].get("MeasurePoint", [])
            points.update(values)
        return sorted(points)
