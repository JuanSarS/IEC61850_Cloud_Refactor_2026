"""Adapt the compact RMS spectra to the established Harmonics series API."""
import json
import math

from app.utils.flux_utils import escape_flux_string, make_equals_filter

MEASUREMENT = "HarmonicSpectra"


def spectrum_query(bucket, start, stop, filters, every=None):
    lines = [
        f'from(bucket: "{escape_flux_string(bucket)}")',
        f"  |> range(start: {start}, stop: {stop})",
        f'  |> filter(fn: (r) => r._measurement == "{MEASUREMENT}" and r._field == "spectrum")',
    ]
    for tag in ("MeasurePoint", "signal", "phase"):
        predicate = make_equals_filter(tag, filters.get(tag, []))
        if predicate:
            lines.append(f"  |> filter(fn: (r) => {predicate})")
    if every:
        lines.append(f'  |> aggregateWindow(every: {every}, fn: last, createEmpty: false, timeSrc: "_time")')
    lines.append('  |> keep(columns: ["_time", "_value", "MeasurePoint", "signal", "phase"])')
    return "\n".join(lines)


def expand_spectrum(record, fields, filters):
    row = record.values
    try:
        spectrum = json.loads(row["_value"])
    except (KeyError, TypeError, ValueError):
        return
    if not isinstance(spectrum, dict) or spectrum.get("quality") != "valid":
        return
    allowed_orders = set(filters.get("order", []))
    for order, rms, phase, _percent in spectrum.get("orders", []):
        if allowed_orders and str(order) not in allowed_orders:
            continue
        values = {
            "order_num": order, "amplitude": rms, "phase_deg": phase,
            "THD_percent": spectrum.get("thd_percent"), "latency_ms": spectrum.get("latency_ms"),
        }
        for field in fields:
            if values[field] is not None:
                yield {**row, "_field": field, "_value": values[field], "order": str(order)}


def historical_rms(row):
    if row.get("_field") == "amplitude" and row.get("_value") is not None:
        try:
            return {**row, "_value": float(row["_value"]) / math.sqrt(2)}
        except (TypeError, ValueError):
            return row
    return row
