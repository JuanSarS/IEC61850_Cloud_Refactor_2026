from __future__ import annotations

import argparse
import csv
import json
import os
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from influxdb_client import Point

from common import parse_timestamp, run_consumer


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


DEFAULT_HARM_F0 = _env_float("HARM_F0", 60.0)
DEFAULT_HARM_FS = _env_float("HARM_FS", 4800.0)
DEFAULT_HARM_MAX_ORDER = _env_int("HARM_MAX_ORDER", 50)
DEFAULT_HARM_WINDOW_CYCLES = _env_float("HARM_WINDOW_CYCLES", 1.0)
DEFAULT_HARM_OVERLAP = _env_float("HARM_OVERLAP", 0.5)
DEFAULT_HARM_WINDOW = os.getenv("HARM_WINDOW", "rect")
DEFAULT_HARM_AUTO_FS = os.getenv("HARM_AUTO_FS", "1").strip().lower() not in {"0", "false", "no", "off"}
DEFAULT_HARM_FS_MIN = _env_float("HARM_FS_MIN", 100.0)
DEFAULT_HARM_FS_MAX = _env_float("HARM_FS_MAX", 50000.0)
DEFAULT_HARM_FS_MEDIAN_WINDOW = _env_int("HARM_FS_MEDIAN_WINDOW", 32)
DEFAULT_HARM_FS_UPDATE_RATIO = _env_float("HARM_FS_UPDATE_RATIO", 0.02)


def _coalesce_timestamp(raw_ts: str) -> str:
    """Return an RFC3339 timestamp accepted by Influx for both legacy and ISO inputs."""
    if "T" in raw_ts and raw_ts.endswith("Z"):
        return raw_ts
    return parse_timestamp(raw_ts)


def _parse_message_timestamp_to_epoch(raw_ts: str) -> Optional[float]:
    try:
        if "T" in raw_ts and raw_ts.endswith("Z"):
            if "." in raw_ts:
                main, frac_z = raw_ts.split(".", 1)
                frac = frac_z[:-1]
                frac = frac.ljust(6, "0")[:6]
                dt = datetime.strptime(f"{main}.{frac}", "%Y-%m-%dT%H:%M:%S.%f").replace(tzinfo=timezone.utc)
            else:
                dt = datetime.strptime(raw_ts[:-1], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            return dt.timestamp()

        # Legacy format: YYYY/MM/DD HH:MM:SS.fffffffff (micro/nano accepted)
        if "." in raw_ts:
            main, frac = raw_ts.split(".", 1)
            frac = frac.ljust(6, "0")[:6]
            dt = datetime.strptime(f"{main}.{frac}", "%Y/%m/%d %H:%M:%S.%f")
        else:
            dt = datetime.strptime(raw_ts, "%Y/%m/%d %H:%M:%S")
        return dt.timestamp()
    except Exception:
        return None


class SamplingRateEstimator:
    def __init__(self, fs_min: float, fs_max: float, median_window: int):
        self.fs_min = fs_min
        self.fs_max = fs_max
        self.median_window = max(5, int(median_window))
        self.dt_min = 1.0 / max(self.fs_max, 1e-9)
        self.dt_max = 1.0 / max(self.fs_min, 1e-9)
        self._last_ts: Dict[str, float] = {}
        self._dt_hist: Dict[str, Deque[float]] = {}

    def estimate(self, stream_key: str, raw_ts: str) -> Optional[float]:
        ts = _parse_message_timestamp_to_epoch(raw_ts)
        if ts is None:
            return None

        prev = self._last_ts.get(stream_key)
        self._last_ts[stream_key] = ts
        if prev is None:
            return None

        dt = ts - prev
        if dt <= 0:
            return None
        if dt < self.dt_min or dt > self.dt_max:
            # Ignore impossible / clearly outlier intervals.
            return None

        hist = self._dt_hist.setdefault(stream_key, deque(maxlen=self.median_window))
        hist.append(float(dt))
        if len(hist) < 3:
            return None

        median_dt = float(np.median(np.asarray(hist, dtype=float)))
        if median_dt <= 0:
            return None
        fs = 1.0 / median_dt
        if fs < self.fs_min or fs > self.fs_max:
            return None
        return fs


class HarmonicProcessor:
    def __init__(
        self,
        f0: float = 60.0,
        fs: float = 4800.0,
        max_order: int = 50,
        window_cycles: float = 1.0,
        overlap: float = 0.5,
        window: str = "rect",
        fs_update_ratio: float = 0.02,
    ):
        self.f0 = f0
        self.fs = fs
        self.max_order = max_order
        self.window_cycles = window_cycles
        self.overlap = overlap
        self.fs_update_ratio = max(0.0, fs_update_ratio)
        self.window = window.lower()
        self.buffers: Dict[str, Deque[float]] = {}
        self.fs_by_key: Dict[str, float] = {}
        self.window_samples_by_key: Dict[str, int] = {}
        self.step_samples_by_key: Dict[str, int] = {}

        self.window_samples = self._window_samples_for_fs(self.fs)
        self.step_samples = self._step_samples_for_window(self.window_samples)

    def _window_samples_for_fs(self, fs_hz: float) -> int:
        return max(4, int(round(self.window_cycles * fs_hz / self.f0)))

    def _step_samples_for_window(self, window_samples: int) -> int:
        return int(round(window_samples * (1.0 - self.overlap)))

    def _needs_reconfigure(self, key: str, fs_hz: float) -> bool:
        prev_fs = self.fs_by_key.get(key)
        if prev_fs is None:
            return True
        if prev_fs <= 0:
            return True
        return abs(fs_hz - prev_fs) / prev_fs >= self.fs_update_ratio

    def _reconfigure_key(self, key: str, fs_hz: float) -> None:
        window_samples = self._window_samples_for_fs(fs_hz)
        step_samples = self._step_samples_for_window(window_samples)
        maxlen = window_samples if step_samples <= 0 else max(window_samples + step_samples, window_samples)

        prev_buf = self.buffers.get(key)
        if prev_buf:
            keep = min(len(prev_buf), window_samples)
            tail = list(prev_buf)[-keep:]
            self.buffers[key] = deque(tail, maxlen=maxlen)
        else:
            self.buffers[key] = deque(maxlen=maxlen)

        self.fs_by_key[key] = fs_hz
        self.window_samples_by_key[key] = window_samples
        self.step_samples_by_key[key] = step_samples

    def _get_buffer(self, key: str, fs_hz: float) -> Deque[float]:
        if self._needs_reconfigure(key, fs_hz):
            self._reconfigure_key(key, fs_hz)
        return self.buffers[key]

    def add_sample(self, key: str, value: float, fs_hz: Optional[float] = None):
        use_fs = float(fs_hz) if fs_hz and fs_hz > 0 else self.fs
        buf = self._get_buffer(key, use_fs)
        buf.append(value)
        window_samples = self.window_samples_by_key[key]
        if len(buf) >= window_samples:
            x = np.array(list(buf)[-window_samples:], dtype=float)
            amp, phase = self._compute_harmonics(x)
            for _ in range(self.step_samples_by_key[key]):
                if buf:
                    buf.popleft()
            return amp, phase, use_fs
        return None

    def _compute_harmonics(self, x: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        x = x - np.mean(x)
        n = len(x)

        if self.window == "hann":
            win = np.hanning(n)
        else:
            win = np.ones(n)

        xw = x * win
        sum_win = max(float(np.sum(win)), 1e-12)
        t = np.arange(n, dtype=float) / float(self.fs)

        amp = np.zeros(self.max_order)
        pha = np.zeros(self.max_order)
        for k in range(1, self.max_order + 1):
            fk = k * self.f0
            # Evaluate the exact harmonic frequency instead of the nearest FFT bin.
            # This keeps the harmonic estimate stable even when fs/f0 is non-integer.
            basis = np.exp(-1j * 2.0 * np.pi * fk * t)
            coef = np.sum(xw * basis)
            amp[k - 1] = (2.0 * np.abs(coef)) / sum_win
            pha[k - 1] = np.angle(coef, deg=True)
        return amp, pha


def _build_harmonic_records(
    value: Dict[str, Any],
    latency_ms: float,
    processor: HarmonicProcessor,
    fs_estimator: Optional[SamplingRateEstimator] = None,
    auto_fs: bool = DEFAULT_HARM_AUTO_FS,
) -> List[Dict[str, Any]]:
    ts_raw = str(value["timeStamp"])
    ts = _coalesce_timestamp(ts_raw)
    measure = value.get("MeasurePoint", "MP")

    detected_fs: Optional[float] = None
    try:
        msg_fs = float(value.get("sampling_hz", 0.0))
        if msg_fs > 0:
            detected_fs = msg_fs
    except Exception:
        detected_fs = None

    if detected_fs is None and auto_fs and fs_estimator is not None:
        detected_fs = fs_estimator.estimate(str(measure), ts_raw)

    records: List[Dict[str, Any]] = []
    if "voltages" not in value and "currents" not in value:
        return records

    for signal_type in ["voltages", "currents"]:
        if signal_type not in value:
            continue

        arr = value[signal_type]
        for i, phase in enumerate(["A", "B", "C"]):
            key = f"{measure}_{signal_type}_{phase}"
            sample_value = float(arr[i])
            res = processor.add_sample(key, sample_value, fs_hz=detected_fs)

            if res is None:
                continue

            amp, phase_deg, used_fs = res
            if amp[0] > 0:
                thd = (np.sqrt(np.sum(amp[1:] ** 2)) / amp[0]) * 100.0
            else:
                thd = 0.0

            for order in range(1, processor.max_order + 1):
                records.append(
                    {
                        "measurement": "Harmonics",
                        "MeasurePoint": str(measure),
                        "signal": str(signal_type),
                        "phase": str(phase),
                        "order": int(order),
                        "amplitude": abs(float(amp[order - 1])),
                        "phase_deg": float(phase_deg[order - 1]),
                        "THD_percent": float(thd),
                        "latency_ms": float(latency_ms),
                        "order_num": int(order),
                        "sampling_hz": float(used_fs),
                        "time": ts,
                    }
                )

    return records


proc = HarmonicProcessor(
    f0=DEFAULT_HARM_F0,
    fs=DEFAULT_HARM_FS,
    max_order=DEFAULT_HARM_MAX_ORDER,
    window_cycles=DEFAULT_HARM_WINDOW_CYCLES,
    overlap=DEFAULT_HARM_OVERLAP,
    window=DEFAULT_HARM_WINDOW,
    fs_update_ratio=DEFAULT_HARM_FS_UPDATE_RATIO,
)

fs_estimator = SamplingRateEstimator(
    fs_min=DEFAULT_HARM_FS_MIN,
    fs_max=DEFAULT_HARM_FS_MAX,
    median_window=DEFAULT_HARM_FS_MEDIAN_WINDOW,
)


def process_harmonics(value: Dict[str, Any], latency_ms: float):
    records = _build_harmonic_records(
        value,
        latency_ms,
        proc,
        fs_estimator=fs_estimator,
        auto_fs=DEFAULT_HARM_AUTO_FS,
    )
    if not records:
        return None

    points: List[Point] = []
    for r in records:
        points.append(
            Point(r["measurement"])
            .tag("MeasurePoint", r["MeasurePoint"])
            .tag("signal", r["signal"])
            .tag("phase", r["phase"])
            .tag("order", r["order"])
            .field("amplitude", r["amplitude"])
            .field("phase_deg", r["phase_deg"])
            .field("THD_percent", r["THD_percent"])
            .field("latency_ms", r["latency_ms"])
            .field("order_num", r["order_num"])
            .field("sampling_hz", r["sampling_hz"])
            .time(r["time"])
        )
    return points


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
                "phase_deg": float(candidates[-1]["phase_deg"]),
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


def run_harmonic_debug(
    debug_input: str,
    out_dir: str,
    f0: float,
    fs: float,
    max_order: int,
    window_cycles: float,
    overlap: float,
    window: str,
    auto_fs: bool,
) -> None:
    messages = _load_debug_messages(debug_input)
    if not messages:
        raise ValueError("No hay mensajes para debug")

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    _plot_input_cycle(messages, out)

    local_proc = HarmonicProcessor(
        f0=f0,
        fs=fs,
        max_order=max_order,
        window_cycles=window_cycles,
        overlap=overlap,
        window=window,
        fs_update_ratio=DEFAULT_HARM_FS_UPDATE_RATIO,
    )

    local_fs_estimator = SamplingRateEstimator(
        fs_min=DEFAULT_HARM_FS_MIN,
        fs_max=DEFAULT_HARM_FS_MAX,
        median_window=DEFAULT_HARM_FS_MEDIAN_WINDOW,
    )

    stored_records: List[Dict[str, Any]] = []
    for msg in messages:
        stored_records.extend(
            _build_harmonic_records(
                msg,
                latency_ms=0.0,
                processor=local_proc,
                fs_estimator=local_fs_estimator,
                auto_fs=auto_fs,
            )
        )

    csv_path = out / "harmonics_debug_records.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "measurement",
                "MeasurePoint",
                "signal",
                "phase",
                "order",
                "amplitude",
                "phase_deg",
                "THD_percent",
                "latency_ms",
                "order_num",
                "sampling_hz",
                "time",
            ],
        )
        writer.writeheader()
        writer.writerows(stored_records)

    _plot_records(stored_records, out)

    print(f"[DEBUG] Input cycle plot: {out / 'harmonics_debug_input_cycle.png'}")
    print(f"[DEBUG] Stored harmonic records CSV: {csv_path}")
    print(f"[DEBUG] Stored harmonic plots folder: {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Harmonic consumer + local debug mode")
    parser.add_argument("--debug-input", default="", help="Ruta JSON/JSONL del ciclo generado por producer debug")
    parser.add_argument("--debug-out-dir", default="debug_output", help="Carpeta de salida para plots/csv")
    parser.add_argument("--f0", type=float, default=DEFAULT_HARM_F0)
    parser.add_argument("--fs", type=float, default=DEFAULT_HARM_FS)
    parser.add_argument("--max-order", type=int, default=DEFAULT_HARM_MAX_ORDER)
    parser.add_argument("--window-cycles", type=float, default=DEFAULT_HARM_WINDOW_CYCLES)
    parser.add_argument("--overlap", type=float, default=DEFAULT_HARM_OVERLAP)
    parser.add_argument("--window", choices=["rect", "hann"], default=DEFAULT_HARM_WINDOW)
    parser.add_argument("--auto-fs", dest="auto_fs", action="store_true", default=DEFAULT_HARM_AUTO_FS)
    parser.add_argument("--no-auto-fs", dest="auto_fs", action="store_false")
    args = parser.parse_args()

    if args.debug_input:
        run_harmonic_debug(
            debug_input=args.debug_input,
            out_dir=args.debug_out_dir,
            f0=args.f0,
            fs=args.fs,
            max_order=args.max_order,
            window_cycles=args.window_cycles,
            overlap=args.overlap,
            window=args.window,
            auto_fs=args.auto_fs,
        )
    else:
        print(
            f"[HARMONIC] runtime settings: fs={DEFAULT_HARM_FS}, f0={DEFAULT_HARM_F0}, "
            f"max_order={DEFAULT_HARM_MAX_ORDER}, window_cycles={DEFAULT_HARM_WINDOW_CYCLES}, "
            f"overlap={DEFAULT_HARM_OVERLAP}, window={DEFAULT_HARM_WINDOW}, auto_fs={DEFAULT_HARM_AUTO_FS}, "
            f"fs_min={DEFAULT_HARM_FS_MIN}, fs_max={DEFAULT_HARM_FS_MAX}, fs_median_window={DEFAULT_HARM_FS_MEDIAN_WINDOW}"
        )
        run_consumer("harmonic_consumer", "harmonics", process_harmonics)
