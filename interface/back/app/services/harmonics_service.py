from app.utils.flux_utils import escape_flux_string
from signal_processing.timestamps import timestamp_ns

from collections import defaultdict
from threading import BoundedSemaphore
import json
import os
import time

import numpy as np

from signal_processing.harmonics import HarmonicSettings, analyze_window, channel_spectrum, window_metadata

SIGNALS = ("voltages", "currents")
CHANNELS = tuple((signal, phase) for signal in SIGNALS for phase in "ABC")
FIELDS = tuple(f"{kind}_Phase{phase}" for kind in ("V", "I") for phase in "ABC")
RATES = ("replay_sample_rate_hz", "sampling_hz", "sample_rate_hz")
SEQUENCES = ("replay_sample_index", "sample_index", "smpCnt")
SPECTRUM_FIELDS = ("spectrum", "window_start_ns", "window_end_ns", "f0_hz", "observed_f0_hz", "sampling_hz",
                   "received_samples", "unique_samples", "expected_samples", "coverage", "quality",
                   "quality_reasons", "method", "valid_orders")
SECOND_NS = 1_000_000_000


class HarmonicsBusy(RuntimeError):
    pass


class IntervalTooLarge(ValueError):
    pass


def parse_ns(value):
    if not isinstance(value, str):
        raise ValueError("Envía tiempos como texto ISO con zona horaria o nanosegundos UTC.")
    ns = int(value) if value.isascii() and value.isdigit() and len(value) <= 19 else timestamp_ns(value)
    if not 0 < ns < 9_223_372_036_854_775_807:
        raise ValueError("Timestamp fuera de rango.")
    return ns


def _stream(influx, flux, cap):
    stream = influx.query_stream(flux)
    try:
        for index, record in enumerate(stream):
            if index >= cap:
                raise IntervalTooLarge("La consulta excede el límite de datos.")
            yield record.values
    finally:
        if hasattr(stream, "close"):
            stream.close()


class HarmonicService:
    def __init__(self, influx, units, *, settings=None, max_ms=2000, max_samples=12_000, clock=time.time_ns):
        self.influx = influx
        self.units = units
        self.settings = settings or HarmonicSettings.from_env()
        self.max_ns = min(5000, max(100, max_ms)) * 1_000_000
        self.max_samples = min(30_000, max(100, max_samples))
        self.clock = clock
        self.gate = BoundedSemaphore(1)

    def _query(self, measurement, mp, start, end, fields, limit, newest=False):
        predicate = " or ".join(f'r._field == "{field}"' for field in fields)
        return "\n".join((
            f'from(bucket: "{escape_flux_string(self.influx.bucket)}")',
            f'|> range(start: time(v: {start}), stop: time(v: {end}))',
            f'|> filter(fn: (r) => r._measurement == "{measurement}" and ({predicate}))',
            f'|> filter(fn: (r) => r.MeasurePoint == "{escape_flux_string(mp)}")',
            '|> sort(columns: ["_time"], desc: true)' if newest else "",
            f'|> limit(n: {limit})',
            '|> map(fn: (r) => ({r with sample_ns: int(v: r._time)}))',
        ))

    def _measure_point(self, payload):
        mp = payload.get("measure_point")
        if not isinstance(mp, str) or not mp.strip() or len(mp) > 128 or any(ord(c) < 32 for c in mp):
            raise ValueError("Selecciona un MeasurePoint.")
        return mp

    def execute(self, mode, payload):
        if not isinstance(payload, dict):
            raise ValueError("Se requiere un objeto JSON.")
        mp = self._measure_point(payload)
        if not self.gate.acquire(blocking=False):
            raise HarmonicsBusy("Hay otra consulta de armónicos en curso. Intenta de nuevo.")
        try:
            return self._calculate(mp, payload) if mode == "calculate" else self._stored(mp, payload)
        finally:
            self.gate.release()

    def _calculate(self, mp, payload):
        start, end = parse_ns(payload.get("start_ns")), parse_ns(payload.get("end_ns"))
        if end <= start:
            raise ValueError("B debe ser posterior a A.")
        if end - start > self.max_ns:
            raise IntervalTooLarge(f"El intervalo máximo es {self.max_ns / SECOND_NS:g} s.")
        fields = (*FIELDS, *RATES, *SEQUENCES, "timestamp_validated", "timestamp_origin")
        rows = defaultdict(dict)
        flux = self._query("Measurements", mp, start, end, fields, self.max_samples + 1)
        for row in _stream(self.influx, flux, len(fields) * (self.max_samples + 1)):
            rows[int(row["sample_ns"])][row["_field"]] = row["_value"]
            if len(rows) > self.max_samples:
                raise IntervalTooLarge("Demasiadas muestras. Acorta A–B.")
        if not rows:
            return {"status": "no_data", "measure_point": mp}
        stamps = sorted(rows)
        data = [rows[ns] for ns in stamps]
        # Incomplete electrical rows count against coverage. They cannot be filled with zeros.
        data_indices = [i for i, row in enumerate(data) if all(row.get(field) is not None for field in FIELDS)]
        complete = [data[i] for i in data_indices]
        counts_present = any(row.get("smpCnt") is not None for row in complete)
        seq_present = any(row.get(key) is not None for row in complete for key in SEQUENCES[:2])
        auto_fs = os.getenv("HARM_AUTO_FS", "1").lower() not in {"0", "false", "no", "off"}
        result = analyze_window(
            [stamps[i] for i in data_indices], [[row[field] for field in FIELDS] for row in complete] or
            np.empty((0, len(FIELDS))), start, end, settings=self.settings,
            source_rates=[next((row[key] for key in RATES if row.get(key) is not None),
                               None if auto_fs else self.settings.nominal_fs_hz) for row in complete],
            sequences=[next((row[key] for key in SEQUENCES if row.get(key) is not None), None) for row in complete],
            wrapping_counter=counts_present and not seq_present,
            trusted_times=[row.get("timestamp_validated") for row in complete],
        )
        window = window_metadata(result)
        origins = {row["timestamp_origin"] for row in complete if isinstance(row.get("timestamp_origin"), str)}
        if origins:
            window["timestamp_origins"] = sorted(origins)
        if len(complete) != len(data):
            window["quality_reasons"].append("incomplete_phase_rows")
            window["received_samples"] = len(data)
            if window["quality"] == "valid":
                window["quality"] = "degraded"
        return self._response(mp, window, {key: channel_spectrum(result, i) for i, key in enumerate(CHANNELS)})

    def _stored(self, mp, payload):
        scope = payload.get("scope", "latest")
        if scope not in {"latest", "selection", "historical"}:
            raise ValueError("Modo de espectro almacenado inválido.")
        if scope == "latest":
            end = self.clock() + 1
            start = end - 120 * SECOND_NS
        elif scope == "historical":
            anchor = parse_ns(payload.get("timestamp_ns"))
            start, end = anchor - 1, anchor + 3 * SECOND_NS
        else:
            left, right = parse_ns(payload.get("start_ns")), parse_ns(payload.get("end_ns"))
            if not 0 < right - left <= 60 * SECOND_NS:
                raise ValueError("La selección almacenada debe durar hasta 60 s.")
            start, end = left, right + 3 * SECOND_NS
        # An individual field is one Flux table per channel. The cap bounds the
        # number of windows fetched, including old compact points without JSON metadata.
        per_table = 60 if scope == "latest" else 330
        flux = self._query("HarmonicSpectra", mp, start, end, SPECTRUM_FIELDS, per_table, newest=True)
        points = defaultdict(dict)
        for row in _stream(self.influx, flux, per_table * len(CHANNELS) * len(SPECTRUM_FIELDS)):
            key = (int(row["sample_ns"]), row.get("signal"), row.get("phase"))
            if key[1:] in CHANNELS:
                points[key][row["_field"]] = row["_value"]

        groups = defaultdict(dict)
        for (stamp, signal, phase), fields in points.items():
            try:
                spectrum = json.loads(fields["spectrum"])
                window = spectrum.get("window") or self._legacy_window(fields)
                if int(window["end_ns"]) != stamp or not spectrum.get("orders"):
                    continue
                if window.get("quality") not in {"valid", "degraded"}:
                    continue
                groups[(int(window["start_ns"]), stamp)][(signal, phase)] = (window, spectrum)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        ordered = sorted(groups, key=lambda key: (scope == "historical" and key[1] == anchor, key[1]), reverse=True)
        for lo, hi in ordered:
            if scope == "historical" and not lo <= anchor <= hi:
                continue
            if scope == "selection" and not (lo < right and hi > left):
                continue
            group = groups[(lo, hi)]
            if set(group) != set(CHANNELS):
                continue
            window, baseline = group[CHANNELS[0]]
            orders = [row[0] for row in baseline["orders"]]
            if len(orders) != window.get("valid_orders") or any(
                other != window or [row[0] for row in spec["orders"]] != orders
                for other, spec in group.values()
            ):
                continue
            if scope == "latest" and window["quality"] != "valid":
                continue
            return self._response(mp, window, {key: pair[1] for key, pair in group.items()})
        return {"status": "no_data", "measure_point": mp}

    @staticmethod
    def _legacy_window(fields):
        return {
            "start_ns": str(fields["window_start_ns"]), "end_ns": str(fields["window_end_ns"]),
            "f0_hz": fields.get("f0_hz"), "observed_f0_hz": fields.get("observed_f0_hz"),
            "sampling_hz": fields.get("sampling_hz"), "expected_samples": fields.get("expected_samples"),
            "received_samples": fields.get("received_samples"), "unique_samples": fields.get("unique_samples"),
            "coverage": fields.get("coverage"), "quality": fields["quality"], "method": fields.get("method"),
            "quality_reasons": [x for x in fields.get("quality_reasons", "").split(",") if x],
            "valid_orders": fields.get("valid_orders"),
        }

    def _response(self, mp, window, spectra):
        units = self.units.get(mp, {})
        return {
            "status": "ok", "measure_point": mp, "window": window,
            "channels": [
                {"signal": signal, "phase": phase, "unit": units.get(signal),
                 "orders": spec["orders"], "thd_percent": spec["thd_percent"]}
                for (signal, phase), spec in spectra.items()
            ],
        }
