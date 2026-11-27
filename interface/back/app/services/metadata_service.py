import time
from threading import Lock

from app.schema import DEFAULT_VIEWS, PROJECT_SCHEMA
from app.utils.flux_utils import escape_flux_string


class MetadataService:
    def __init__(self, influx_service, cache_ttl_sec):
        self.influx_service = influx_service
        self.cache_ttl_sec = max(20, cache_ttl_sec)
        self._cache = None
        self._cache_at = float("-inf")
        self._lock = Lock()

    def get_schema(self, force_refresh=False):
        with self._lock:
            now = time.monotonic()
            age = now - self._cache_at
            if self._cache and age < (5 if force_refresh else self.cache_ttl_sec):
                return self._cache
            bucket = escape_flux_string(self.influx_service.bucket)
            queries = [
                ("points", "MeasurePoint", "-24h",
                 'r._measurement == "Measurements" or r._measurement == "ClarkeMeasurements" or '
                 'r._measurement == "Harmonics" or r._measurement == "HarmonicSpectra" or r._measurement == "HarmonicEstimation"'),
                ("consumer", "consumer", "-10m", 'r._measurement == "latency" or r._measurement == "throughput"'),
                ("topic", "topic", "-10m", 'r._measurement == "latency" or r._measurement == "throughput"'),
            ]
            flux = ['import "influxdata/influxdb/schema"']
            for output, tag, duration, predicate in queries:
                flux.append(f'schema.tagValues(bucket: "{bucket}", tag: "{tag}", start: {duration}, '
                            f'predicate: (r) => {predicate}) |> limit(n: 1000) |> yield(name: "{output}")')
            tags = {key: set() for key, *_ in queries}
            for record in self.influx_service.query_stream("\n".join(flux)):
                result, value = record.values.get("result"), record.values.get("_value")
                if result in tags and value is not None:
                    tags[result].add(str(value))
            tags = {name: sorted(values) for name, values in tags.items()}
            dynamic = {
                "MeasurePoint": tags["points"], "consumer": tags["consumer"], "topic": tags["topic"],
                "signal": ["voltages", "currents"], "phase": ["A", "B", "C"],
                "order": [str(order) for order in range(1, 51)],
            }
            measurements = {
                name: {
                    "expected_tags": definition["tags"], "expected_fields": definition["fields"],
                    "discovered_fields": definition["fields"],
                    "discovered_tag_values": {tag: dynamic.get(tag, []) for tag in definition["tags"]},
                    "default_view": DEFAULT_VIEWS.get(name, {}),
                }
                for name, definition in PROJECT_SCHEMA.items()
            }
            self._cache = {
                "bucket": self.influx_service.bucket, "org": self.influx_service.org, "measurements": measurements,
                "generated_at_epoch_ms": int(time.time() * 1000),
            }
            self._cache_at = time.monotonic()
            return self._cache

    def get_measure_points(self):
        return self.get_schema()["measurements"]["Measurements"]["discovered_tag_values"]["MeasurePoint"]
