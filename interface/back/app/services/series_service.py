import json
from itertools import chain
import logging
import math
import statistics
import time
from datetime import datetime, timezone
from typing import Dict, List

from app.schema import PROJECT_SCHEMA
from app.services.harmonic_storage import expand_spectrum, historical_rms, spectrum_query
from app.utils.flux_utils import escape_flux_string, make_equals_filter
from app.utils.time_utils import expr_to_epoch_us, normalize_time_param, pick_aggregate_every

logger = logging.getLogger(__name__)


class SeriesService:
    def __init__(
        self,
        influx_service,
        default_max_points: int,
        max_query_points: int,
        sample_interval_us: int,
        measure_point_units=None,
    ) -> None:
        self.influx_service = influx_service
        self.default_max_points = max(200, default_max_points)
        self.max_query_points = max(500, max_query_points)
        self.sample_interval_us = max(1, sample_interval_us)
        self.measure_point_units = measure_point_units or {}

    def _dt_to_epoch_us(self, value) -> int:
        if isinstance(value, datetime):
            dt = value
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            delta = dt.astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
            return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
        if isinstance(value, str):
            clean = value[:-1] + "+00:00" if value.endswith("Z") else value
            dt = datetime.fromisoformat(clean)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            delta = dt.astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
            return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
        raise ValueError(f"Unsupported timestamp value: {value}")

    def _unit(self, field, tags):
        if field.endswith("_ms"):
            return "ms"
        if field in {"messages_per_sec", "samples_per_sec", "samples_persisted_per_sec"}:
            return "mensajes/s" if field.startswith("messages") else "muestras/s"
        units = self.measure_point_units.get(tags.get("MeasurePoint"), {})
        if field.startswith("V_") or field.endswith("_v"):
            return units.get("voltages")
        if field.startswith("I_") or field.endswith("_i"):
            return units.get("currents")
        return None

    def _decimate(self, epoch_us: List[int], values: List[float], max_points: int):
        size = len(epoch_us)
        if size <= max_points:
            return epoch_us, values

        stride = max(1, math.ceil(size / max_points))
        sampled_epoch = epoch_us[::stride]
        sampled_values = values[::stride]

        if sampled_epoch[-1] != epoch_us[-1]:
            sampled_epoch.append(epoch_us[-1])
            sampled_values.append(values[-1])

        return sampled_epoch, sampled_values

    def _normalize_filters(self, measurement: str, filters: Dict) -> Dict[str, List[str]]:
        allowed_tags = set(PROJECT_SCHEMA[measurement]["tags"])
        normalized = {}
        for key, value in (filters or {}).items():
            if key not in allowed_tags:
                continue
            if value is None:
                continue
            if isinstance(value, list):
                clean = [str(v) for v in value if str(v).strip()]
            else:
                clean = [str(value)] if str(value).strip() else []
            if clean:
                normalized[key] = clean
        return normalized

    def query(self, payload: Dict) -> Dict:
        if not isinstance(payload, dict):
            raise ValueError("Request body must be a JSON object")

        measurement = payload.get("measurement")
        if measurement not in PROJECT_SCHEMA:
            raise ValueError(f"Unsupported measurement: {measurement}")

        known_fields = set(PROJECT_SCHEMA[measurement]["fields"])
        fields = payload.get("fields") or PROJECT_SCHEMA[measurement]["fields"]
        fields = [str(field) for field in fields if str(field) in known_fields]
        if not fields:
            raise ValueError("At least one valid field is required")

        max_points = int(payload.get("max_points") or self.default_max_points)
        max_points = max(200, min(max_points, self.max_query_points))

        mode = str(payload.get("mode") or "auto").lower()
        if mode not in {"auto", "raw", "aggregate"}:
            raise ValueError("mode must be one of: auto, raw, aggregate")

        start_expr, _ = normalize_time_param(payload.get("start"), "-5s")
        stop_expr, _ = normalize_time_param(payload.get("stop"), "now()")

        now_epoch_us = int(time.time() * 1_000_000)
        start_epoch_us = expr_to_epoch_us(start_expr, now_epoch_us)
        stop_epoch_us = expr_to_epoch_us(stop_expr, now_epoch_us)
        if stop_epoch_us <= start_epoch_us:
            raise ValueError("stop must be greater than start")

        range_us = stop_epoch_us - start_epoch_us
        estimated_raw_points = max(1, int(range_us / self.sample_interval_us))

        waveform = measurement in {"Measurements", "ClarkeMeasurements"}
        aggregate_requested = mode == "aggregate"
        # For instantaneous waveforms, auto is lossless or explicitly rejected.
        # It must never silently turn a 60 Hz waveform into a false low-frequency trace.
        if waveform and not aggregate_requested and range_us > max_points * self.sample_interval_us * 1.03:
            raise ValueError("Ventana demasiado larga para forma de onda sin reducir muestras. Acorte el rango o aumente Max puntos (hasta 200000), o seleccione Resumen agregado.")
        aggregate_auto = not waveform and mode == "auto" and estimated_raw_points > max_points
        aggregate_applied = aggregate_requested or aggregate_auto

        every = payload.get("every")
        if aggregate_applied:
            if every:
                every_value = str(every)
                import re
                if not re.fullmatch(r"[1-9]\d*(?:us|ms|s|m|h|d|w)", every_value):
                    raise ValueError("Every debe ser una duracion positiva (ej. 1ms).")
            else:
                every_value = pick_aggregate_every(range_us, max_points)
        else:
            every_value = None

        filters = self._normalize_filters(measurement, payload.get("filters", {}))

        field_predicate = make_equals_filter("_field", fields)

        flux_lines = [
            f'from(bucket: "{escape_flux_string(self.influx_service.bucket)}")',
            f"  |> range(start: {start_expr}, stop: {stop_expr})",
            f'  |> filter(fn: (r) => r._measurement == "{escape_flux_string(measurement)}")',
        ]

        if field_predicate:
            flux_lines.append(f"  |> filter(fn: (r) => {field_predicate})")

        for tag, values in filters.items():
            predicate = make_equals_filter(tag, values)
            if predicate:
                flux_lines.append(f"  |> filter(fn: (r) => {predicate})")

        if aggregate_applied and every_value:
            aggregate_fn = "mean" if waveform else "last"
            time_argument = ', timeSrc: "_time"' if measurement == "Harmonics" else ""
            flux_lines.append(
                f"  |> aggregateWindow(every: {every_value}, fn: {aggregate_fn}, createEmpty: false{time_argument})"
            )

        keep_columns = ["_time", "_field", "_value"] + PROJECT_SCHEMA[measurement]["tags"]
        raw_wave = waveform and not aggregate_applied
        if raw_wave:
            # Refuse oversized tables instead of decimating or returning partial Raw.
            flux_lines.append(f"  |> limit(n: {max_points + 1})")
            flux_lines.append('  |> map(fn: (r) => ({r with sample_ns: int(v: r._time)}))')
            keep_columns.append("sample_ns")
        keep_csv = ", ".join([f'"{column}"' for column in keep_columns])
        flux_lines.append(f"  |> keep(columns: [{keep_csv}])")
        flux_lines.append('  |> sort(columns: ["_time"])')

        flux = "\n".join(flux_lines)

        started = time.perf_counter()
        series_map = {}
        total_raw_points = 0

        rows = (record.values for record in self.influx_service.query_stream(flux))
        if measurement == "Harmonics":
            compact = spectrum_query(self.influx_service.bucket, start_expr, stop_expr, filters, every_value)
            rows = chain(
                (historical_rms(row) for row in rows),
                (row for record in self.influx_service.query_stream(compact)
                 for row in expand_spectrum(record, fields, filters)),
            )

        for row in rows:
            value = row.get("_value")
            timestamp = row.get("_time")
            field = row.get("_field")
            if value is None or timestamp is None or field is None:
                continue

            try:
                numeric_value = float(value)
            except (TypeError, ValueError):
                continue

            if not math.isfinite(numeric_value):
                continue
            exact_ns = row.get("sample_ns")
            epoch_us = int(exact_ns) // 1000 if exact_ns is not None else self._dt_to_epoch_us(timestamp)
            tags = {
                tag: row.get(tag)
                for tag in PROJECT_SCHEMA[measurement]["tags"]
                if row.get(tag) is not None
            }

            tag_signature = "|".join(f"{k}={tags[k]}" for k in sorted(tags.keys()))
            key = f"{field}|{tag_signature}"

            bucket = series_map.setdefault(
                key,
                {
                    "id": key,
                    "field": field,
                    "tags": tags,
                    "epoch_us": [],
                    "values": [],
                    "sub_us_ns": [],
                },
            )
            bucket["epoch_us"].append(epoch_us)
            bucket["values"].append(numeric_value)
            bucket["sub_us_ns"].append(int(exact_ns) % 1000 if exact_ns is not None else 0)
            if raw_wave and len(bucket["values"]) > max_points:
                raise ValueError("La serie real supera Max puntos. Acorta el intervalo Raw.")
            total_raw_points += 1
            if total_raw_points > 12 * self.max_query_points:
                raise ValueError("Demasiadas series o muestras. Reduce el rango o filtra por MeasurePoint.")

        if not series_map:
            elapsed_ms = (time.perf_counter() - started) * 1000
            return {
                "measurement": measurement,
                "series": [],
                "series_count": 0,
                "points": 0,
                "aggregate": {
                    "mode": mode,
                    "applied": aggregate_applied,
                    "every": every_value,
                    "estimated_raw_points": estimated_raw_points,
                    "max_points": max_points,
                    "waveform_exact": waveform and not aggregate_applied,
                    "decimated": False,
                    "function": ("mean" if waveform else "last") if aggregate_applied else None,
                },
                "window": {
                    "start": start_expr,
                    "stop": stop_expr,
                    "range_us": range_us,
                    "start_epoch_us": start_epoch_us,
                    "end_epoch_us": stop_epoch_us,
                    "origin_epoch_us": None,
                },
                "stats": {
                    "query_ms": round(elapsed_ms, 2),
                    "response_kb": 0.0,
                },
            }

        min_epoch = min(min(series["epoch_us"]) for series in series_map.values())

        normalized_series = []
        total_points = 0
        decimated = False
        for item in series_map.values():
            ordered = sorted(zip(item["epoch_us"], item["values"], item["sub_us_ns"]), key=lambda row: (row[0], row[2]))
            epoch_us = [pair[0] for pair in ordered]
            values = [pair[1] for pair in ordered]
            if len(epoch_us) > max_points:
                if waveform and not aggregate_applied:
                    raise ValueError("La serie real supera Max puntos. Acorte la ventana: no se descartaron muestras.")
                decimated = True
                epoch_us, values = self._decimate(epoch_us, values, max_points)
            rel_us = [point - min_epoch for point in epoch_us]
            cadence = None
            if waveform and not aggregate_applied:
                deltas = [b-a for a,b in zip(epoch_us, epoch_us[1:])]
                cadence = {
                    "median_interval_us": statistics.median(deltas) if deltas else None,
                    "gaps_gt_1_5_nominal": sum(dt > 1.5 * self.sample_interval_us for dt in deltas),
                    "nonpositive_intervals": sum(dt <= 0 for dt in deltas),
                    "sample_count": len(epoch_us),
                }

            normalized_series.append(
                {
                    "id": item["id"],
                    "field": item["field"],
                    "tags": item["tags"],
                    "epoch_us": epoch_us,
                    "rel_us": rel_us,
                    "unit": self._unit(item["field"], item["tags"]),
                    **({"epoch_sub_us_ns": [row[2] for row in ordered]} if raw_wave and
                       any(row[2] for row in ordered) else {}),
                    "cadence": cadence,
                    "values": values,
                }
            )
            total_points += len(epoch_us)

        elapsed_ms = (time.perf_counter() - started) * 1000
        result = {
            "measurement": measurement,
            "series": normalized_series,
            "series_count": len(normalized_series),
            "points": total_points,
            "aggregate": {
                "mode": mode,
                "applied": aggregate_applied,
                "every": every_value,
                "estimated_raw_points": estimated_raw_points,
                "max_points": max_points,
                "waveform_exact": waveform and not aggregate_applied and not decimated,
                "function": ("mean" if waveform else "last") if aggregate_applied else None,
                "decimated": decimated,
            },
            "window": {
                "start": start_expr,
                "stop": stop_expr,
                "range_us": range_us,
                "start_epoch_us": start_epoch_us,
                "end_epoch_us": stop_epoch_us,
                "origin_epoch_us": min_epoch,
            },
            "stats": {
                "query_ms": round(elapsed_ms, 2),
                "response_kb": round(len(json.dumps(normalized_series)) / 1024, 2),
                "raw_points": total_raw_points,
            },
        }

        logger.info(
            "series_query measurement=%s fields=%s series=%s points=%s raw=%s aggregate=%s every=%s range_us=%s elapsed_ms=%.2f",
            measurement,
            ",".join(fields),
            result["series_count"],
            total_points,
            total_raw_points,
            aggregate_applied,
            every_value,
            range_us,
            elapsed_ms,
        )

        return result
