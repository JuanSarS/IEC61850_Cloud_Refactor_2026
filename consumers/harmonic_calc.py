from __future__ import annotations

import argparse
import csv
from collections import defaultdict, deque
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Tuple

from influxdb_client import Point

from signal_processing.harmonics import (
    FUNDAMENTAL_HZ, HarmonicResult, HarmonicSettings, analyze_window, channel_spectrum, window_metadata,
)
from signal_processing.timestamps import SECOND_NS, rfc3339

if __package__:
    from .common import InvalidSample, run_consumer, sample_timestamp
else:
    from common import InvalidSample, run_consumer, sample_timestamp

SIGNALS = ("voltages", "currents")
SPECTRUM_MEASUREMENT = "HarmonicSpectra"
REORDER_NS = 2_000_000


def default_settings() -> HarmonicSettings:
    return HarmonicSettings.from_env()


@dataclass
class Sample:
    ns: int
    values: tuple
    labels: tuple
    rate: float | None
    sequence: int | None
    counter: bool
    trusted: bool | None
    latency_ms: float | None
    offset: int | None
    segment: str | None


@dataclass
class Stream:
    start_ns: int
    newest_ns: int
    last_arrival: float
    samples: deque = field(default_factory=deque)


@dataclass
class Spectrum:
    measure: str
    labels: tuple
    latency_ms: float | None
    result: HarmonicResult


class HarmonicProcessor:
    """Buffer time windows per measurement point within a single Kafka partition."""

    def __init__(self, settings=None, *, auto_fs=True, checkpoint=None):
        self.settings = settings or default_settings()
        self.auto_fs = auto_fs
        self.streams = {}
        self.replay_starts = dict(checkpoint or {})
        self.starts = self.replay_starts.copy()
        self.late_samples = 0
        self.idle_seconds = float(os.getenv("HARM_IDLE_FLUSH_SEC", "0"))
        if self.idle_seconds != 0 and not 0.1 <= self.idle_seconds <= 60:
            raise ValueError("HARM_IDLE_FLUSH_SEC must be 0 or 0.1..60")
        self.max_samples = math.ceil((self.settings.window_ns + REORDER_NS) * 100_000 / SECOND_NS) + 10

    def _sample(self, value, latency_ms, offset):
        try:
            labels = tuple((signal, phase) for signal in SIGNALS if signal in value for phase in "ABC")
            if not labels or any(len(value[signal]) != 3 for signal in SIGNALS if signal in value):
                raise InvalidSample("invalid_three_phase_signal")
            samples = tuple(float(x) for signal in SIGNALS if signal in value for x in value[signal])
            rate = next((value[k] for k in ("replay_sample_rate_hz", "sampling_hz", "sample_rate_hz")
                         if value.get(k) is not None), None)
            if rate is None and not self.auto_fs:
                rate = self.settings.nominal_fs_hz
            seq = value.get("replay_sample_index", value.get("sample_index"))
            counter = seq is None
            if counter:
                metadata = value.get("sv_metadata")
                seq = value.get("smpCnt", metadata.get("smp_cnt") if isinstance(metadata, dict) else None)
            rate = float(rate) if rate is not None else None
            seq = int(seq) if seq is not None else None
        except (ValueError, TypeError, OverflowError) as exc:
            raise InvalidSample("invalid_sample_or_sampling_metadata") from exc
        return Sample(
            sample_timestamp(value), samples, labels, rate, seq, counter, value.get("timestamp_validated"),
            latency_ms, offset, value.get("timing_segment"),
        )

    def add(self, value, latency_ms=None, offset=None):
        sample = self._sample(value, latency_ms, offset)
        measure = str(value.get("MeasurePoint", "MP"))
        key = hashlib.blake2s(measure.encode(), digest_size=8).hexdigest()
        now = time.monotonic()
        stream = self.streams.get(measure)
        if stream is None:
            if key not in self.starts and len(self.starts) >= 48:
                raise ValueError("Too many harmonic measurement points on this Kafka partition")
            initial = sample.ns // self.settings.hop_ns * self.settings.hop_ns
            start = self.starts.setdefault(key, initial)
            stream = self.streams[measure] = Stream(start, sample.ns, now)
        if sample.ns < stream.start_ns:
            # Replayed samples preceding the committed window are expected and ignored.
            if sample.ns >= self.replay_starts.get(key, sample.ns):
                self.late_samples += 1
            return []
        stream.samples.append(sample)
        stream.newest_ns = max(stream.newest_ns, sample.ns)
        stream.last_arrival = now
        spectra = self._drain(measure, stream, stream.newest_ns - REORDER_NS)
        if len(stream.samples) > self.max_samples:
            raise RuntimeError("Too many samples in a time window; sample clock stopped")
        return spectra

    def _drain(self, measure, stream, watermark):
        output = []
        duration = self.settings.window_ns
        hop = self.settings.hop_ns
        while stream.samples and stream.start_ns + duration <= watermark:
            end_ns = stream.start_ns + duration
            rows = [row for row in stream.samples if row.ns < end_ns]
            if rows:
                labels = rows[0].labels
                if any(row.labels != labels for row in rows):
                    result = HarmonicResult(
                        stream.start_ns, end_ns, None, None, len(rows), len({r.ns for r in rows}),
                        0.0, "invalid", ("channel_layout_changed",), "none",
                    )
                else:
                    result = analyze_window(
                        [row.ns for row in rows], [row.values for row in rows], stream.start_ns, end_ns,
                        settings=self.settings, source_rates=[row.rate for row in rows],
                        sequences=[row.sequence for row in rows], wrapping_counter=all(row.counter for row in rows),
                        trusted_times=[row.trusted for row in rows],
                        segments=[row.segment for row in rows],
                    )
                output.append(Spectrum(measure, labels, max(rows, key=lambda row: row.ns).latency_ms, result))
                stream.start_ns += hop
                stream.samples = deque(row for row in stream.samples if row.ns >= stream.start_ns)
            else:
                earliest = min(row.ns for row in stream.samples)
                stream.start_ns = ((earliest - duration) // hop + 1) * hop
            key = hashlib.blake2s(measure.encode(), digest_size=8).hexdigest()
            self.starts[key] = stream.start_ns
        return output

    def idle_points(self, now):
        if self.idle_seconds == 0:
            return []
        points = []
        for measure, stream in self.streams.items():
            if stream.samples and now - stream.last_arrival >= self.idle_seconds:
                points.extend(_points(self._drain(measure, stream, stream.newest_ns + self.settings.window_ns)))
        return points

    def next_offset(self, high_offset):
        offsets = [row.offset for stream in self.streams.values() for row in stream.samples
                   if row.offset is not None]
        return min(offsets, default=high_offset)

    def __call__(self, value, latency_ms, offset=None):
        return _points(self.add(value, latency_ms, offset))


def _points(spectra):
    points = []
    for spectrum in spectra:
        result = spectrum.result
        for index, (signal, phase) in enumerate(spectrum.labels):
            record = channel_spectrum(result, index)
            record.update(quality=result.quality, latency_ms=spectrum.latency_ms, window=window_metadata(result))
            point = (Point(SPECTRUM_MEASUREMENT).tag("MeasurePoint", spectrum.measure)
                     .tag("signal", signal).tag("phase", phase).time(result.end_ns)
                     .field("spectrum", json.dumps(record, separators=(",", ":"), allow_nan=False))
                     .field("window_start_ns", result.start_ns).field("window_end_ns", result.end_ns)
                     .field("f0_hz", result.nominal_f0_hz).field("valid_orders", result.valid_orders)
                     .field("received_samples", result.received_samples).field("unique_samples", result.unique_samples)
                     .field("coverage", result.coverage).field("quality", result.quality)
                     .field("quality_reasons", ",".join(result.reasons)).field("method", result.method))
            for key, value in (
                ("sampling_hz", result.effective_fs_hz), ("observed_f0_hz", result.observed_f0_hz),
                ("expected_samples", result.expected_samples), ("latency_ms", spectrum.latency_ms),
                ("THD_percent", record["thd_percent"]),
            ):
                if value is not None:
                    point.field(key, value)
            points.append(point)
    return points


proc = HarmonicProcessor()


def process_harmonics(value, latency_ms):
    return proc(value, latency_ms) or None


def _load_debug_messages(path: str) -> List[Dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Archivo de debug no encontrado: {path}")

    text = p.read_text(encoding="utf-8").strip()
    if not text:
        return []

    if text.startswith("["):
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError("El JSON debe contener una lista de mensajes")
        return data

    # JSON Lines fallback
    messages: List[Dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        messages.append(json.loads(line))
    return messages


def _plot_input_cycle(messages: List[Dict[str, Any]], out_dir: Path) -> None:
    import matplotlib.pyplot as plt

    x = list(range(len(messages)))
    ia = [float(m.get("currents", [0.0, 0.0, 0.0])[0]) for m in messages]
    ib = [float(m.get("currents", [0.0, 0.0, 0.0])[1]) for m in messages]
    ic = [float(m.get("currents", [0.0, 0.0, 0.0])[2]) for m in messages]
    va = [float(m.get("voltages", [0.0, 0.0, 0.0])[0]) for m in messages]
    vb = [float(m.get("voltages", [0.0, 0.0, 0.0])[1]) for m in messages]
    vc = [float(m.get("voltages", [0.0, 0.0, 0.0])[2]) for m in messages]

    fig, axes = plt.subplots(2, 1, figsize=(12, 7), sharex=True)
    axes[0].plot(x, ia, label="I_A")
    axes[0].plot(x, ib, label="I_B")
    axes[0].plot(x, ic, label="I_C")
    axes[0].set_title("Debug Harmonics - Entrada corrientes (1 ciclo)")
    axes[0].grid(True, alpha=0.3)
    axes[0].legend()

    axes[1].plot(x, va, label="V_A")
    axes[1].plot(x, vb, label="V_B")
    axes[1].plot(x, vc, label="V_C")
    axes[1].set_title("Debug Harmonics - Entrada voltajes (1 ciclo)")
    axes[1].set_xlabel("Muestra")
    axes[1].grid(True, alpha=0.3)
    axes[1].legend()

    fig.tight_layout()
    fig.savefig(out_dir / "harmonics_debug_input_cycle.png", dpi=150)
    plt.close(fig)


def _plot_records(records: List[Dict[str, Any]], out_dir: Path) -> None:
    import matplotlib.pyplot as plt

    grouped: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = defaultdict(list)
    for r in records:
        grouped[(r["MeasurePoint"], r["signal"], r["phase"])].append(r)

    for (measure, signal, phase), rows in grouped.items():
        orders = sorted({int(r["order_num"]) for r in rows})
        by_order: Dict[int, Dict[str, float]] = {}
        for order in orders:
            candidates = [r for r in rows if int(r["order_num"]) == order]
            candidates.sort(key=lambda rr: rr["time"])
            by_order[order] = {
                "amplitude": float(candidates[-1]["amplitude"]),
                "phase_deg": candidates[-1]["phase_deg"] if candidates[-1]["phase_deg"] is not None else float("nan"),
            }

        amps = [by_order[o]["amplitude"] for o in orders]
        phases = [by_order[o]["phase_deg"] for o in orders]

        fig, axes = plt.subplots(2, 1, figsize=(12, 7), sharex=True)
        axes[0].bar(orders, amps, color="#0b6aa2")
        axes[0].set_title(f"Amplitud armonica guardada | {measure} {signal} fase {phase}")
        axes[0].set_ylabel("Amplitud")
        axes[0].grid(True, axis="y", alpha=0.25)

        axes[1].bar(orders, phases, color="#d97706")
        axes[1].set_title(f"Fase armonica guardada | {measure} {signal} fase {phase}")
        axes[1].set_xlabel("Orden harmonico")
        axes[1].set_ylabel("Grados")
        axes[1].grid(True, axis="y", alpha=0.25)

        fig.tight_layout()
        filename = f"harmonics_debug_saved_{measure}_{signal}_{phase}.png".replace(" ", "_")
        fig.savefig(out_dir / filename, dpi=150)
        plt.close(fig)


def run_harmonic_debug(debug_input, out_dir, settings, auto_fs):
    import matplotlib
    matplotlib.use("Agg")
    messages = _load_debug_messages(debug_input)
    if not messages:
        raise ValueError("No debug samples")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    _plot_input_cycle(messages, out)
    processor = HarmonicProcessor(settings, auto_fs=auto_fs)
    spectra = []
    for sample in messages:
        spectra.extend(processor.add(sample))
    for measure, stream in processor.streams.items():
        spectra.extend(processor._drain(measure, stream, stream.newest_ns + settings.window_ns))
    stored_records = []
    for spectrum in spectra:
        result = spectrum.result
        for i, (signal, phase) in enumerate(spectrum.labels):
            record = channel_spectrum(result, i)
            for order, amplitude, angle, percentage in record["orders"]:
                stored_records.append({
                    "measurement": SPECTRUM_MEASUREMENT, "MeasurePoint": spectrum.measure,
                    "signal": signal, "phase": phase, "order": order, "amplitude": amplitude,
                    "phase_deg": angle, "THD_percent": record["thd_percent"], "latency_ms": None,
                    "order_num": order, "sampling_hz": result.effective_fs_hz, "time": rfc3339(result.end_ns),
                    "quality": result.quality, "percent": percentage,
                })
    fields = [
        "measurement", "MeasurePoint", "signal", "phase", "order", "amplitude", "phase_deg",
        "THD_percent", "latency_ms", "order_num", "sampling_hz", "time", "quality", "percent",
    ]
    with (out / "harmonics_debug_records.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(stored_records)
    _plot_records(stored_records, out)
    print(f"[DEBUG] {len(spectra)} windows; {len(stored_records)} harmonic rows; output: {out}")


def main():
    defaults = default_settings()
    parser = argparse.ArgumentParser(description="Harmonic consumer + local debug mode")
    parser.add_argument("--debug-input", default="")
    parser.add_argument("--debug-out-dir", default="debug_output")
    parser.add_argument("--f0", type=float, choices=[FUNDAMENTAL_HZ], default=FUNDAMENTAL_HZ)
    parser.add_argument("--fs", type=float, default=defaults.nominal_fs_hz)
    parser.add_argument("--max-order", type=int, default=defaults.max_order)
    parser.add_argument("--window-cycles", type=float, default=defaults.window_cycles)
    parser.add_argument("--overlap", type=float, default=defaults.overlap)
    parser.add_argument("--window", choices=["rect", "hann"], default=defaults.weighting)
    parser.add_argument("--auto-fs", action=argparse.BooleanOptionalAction,
                        default=os.getenv("HARM_AUTO_FS", "1").lower() not in {"0", "false", "no", "off"})
    args = parser.parse_args()
    settings = HarmonicSettings(
        args.fs, args.max_order, args.window_cycles, args.overlap, defaults.min_coverage,
        defaults.max_gap_intervals, args.window,
    )
    if args.debug_input:
        run_harmonic_debug(args.debug_input, args.debug_out_dir, settings, args.auto_fs)
    else:
        print(f"[HARMONIC] f0={args.f0:g} Hz {settings}", flush=True)
        run_consumer(
            "harmonic_consumer", "harmonics",
            processor_factory=lambda checkpoint: HarmonicProcessor(
                settings, auto_fs=args.auto_fs, checkpoint=checkpoint,
            ),
        )


if __name__ == "__main__":
    main()
