"""Estimate electrical harmonics from sample instants on a bounded time window."""
from dataclasses import dataclass
import math
import os

import numpy as np

from .timestamps import SECOND_NS

FUNDAMENTAL_HZ = 60.0


@dataclass(frozen=True)
class HarmonicSettings:
    nominal_fs_hz: float = 4800.0
    max_order: int = 25
    window_cycles: float = 12.0
    overlap: float = 0.0
    min_coverage: float = 0.80
    max_gap_intervals: float = 5.0
    weighting: str = "rect"

    def __post_init__(self):
        if not (120 < self.nominal_fs_hz <= 100_000 and 1 <= self.max_order <= 50
                and 1 <= self.window_cycles <= 120 and 0 <= self.overlap < 1
                and 0.5 <= self.min_coverage <= 1 and 1 <= self.max_gap_intervals <= 12
                and self.weighting in {"rect", "hann"}):
            raise ValueError("Invalid harmonic settings")

    @classmethod
    def from_env(cls):
        return cls(
            nominal_fs_hz=float(os.getenv("HARM_FS", "4800")),
            max_order=int(os.getenv("HARM_DSP_MAX_ORDER", "25")),
            window_cycles=float(os.getenv("HARM_DSP_WINDOW_CYCLES", "12")),
            overlap=float(os.getenv("HARM_DSP_OVERLAP", "0")),
            min_coverage=float(os.getenv("HARM_MIN_COVERAGE", "0.80")),
            max_gap_intervals=float(os.getenv("HARM_MAX_GAP_INTERVALS", "5")),
            weighting=os.getenv("HARM_WINDOW", "rect"),
        )

    @property
    def window_ns(self) -> int:
        return round(self.window_cycles / FUNDAMENTAL_HZ * SECOND_NS)

    @property
    def hop_ns(self) -> int:
        return max(round(SECOND_NS / self.nominal_fs_hz), round(self.window_ns * (1 - self.overlap)))


@dataclass(frozen=True)
class HarmonicResult:
    start_ns: int
    end_ns: int
    effective_fs_hz: float | None
    expected_samples: int | None
    received_samples: int
    unique_samples: int
    coverage: float | None
    quality: str
    reasons: tuple[str, ...]
    method: str
    valid_orders: int = 0
    observed_f0_hz: float | None = None
    rms: np.ndarray | None = None
    phase_deg: np.ndarray | None = None
    percent: np.ndarray | None = None
    thd_percent: np.ndarray | None = None
    nominal_f0_hz: float = FUNDAMENTAL_HZ
    relative_grid: bool = False


def _sampling_intervals(t, rates, sequences, counter, nominal_fs):
    """Find the time grid using source metadata and evidence of integer gaps."""
    dt = np.diff(t)
    hint = None
    if rates is not None:
        hints = rates[np.isfinite(rates)]
        if len(hints):
            hint = float(hints[0])
            if not 120 < hint <= 100_000 or np.any(abs(hints - hint) > 0.01 * hint):
                return None, None, "conflicting_source_rates"

    if sequences is not None:
        known = np.isfinite(sequences[:-1]) & np.isfinite(sequences[1:])
        if known.any():
            seq_delta = np.diff(sequences)
            if counter:
                for modulus in (round(hint or nominal_fs), 65536, round((hint or nominal_fs) / FUNDAMENTAL_HZ)):
                    wrap = known & (seq_delta < 0) & (sequences[:-1] < modulus)
                    candidate = seq_delta + modulus
                    fits = abs(dt - candidate / (hint or nominal_fs)) <= 0.15 / (hint or nominal_fs)
                    seq_delta[wrap & (candidate > 0) & fits] = candidate[wrap & (candidate > 0) & fits]
            if np.any(seq_delta[known] <= 0):
                return None, None, "sequence_discontinuity"
            if hint is None and known.sum() >= 2:
                source_period = np.median(dt[known] / seq_delta[known])
                if np.any(abs(dt[known] / seq_delta[known] - source_period) > 0.15 * source_period):
                    return None, None, "sequence_timestamp_conflict"
                hint = 1.0 / source_period
        else:
            seq_delta = None
    else:
        seq_delta = None

    if hint is None:
        # Lower quartile resists isolated losses. Require a recurring short interval
        # before treating longer intervals as missing samples on the same grid.
        base = np.quantile(dt, .25)
        near = abs(dt - base) <= .12 * base
        if near.sum() >= max(2, .20 * len(dt)):
            period = np.median(dt[near])
        else:
            return None, None, "sampling_grid_unresolved"
    else:
        period = 1 / hint

    with np.errstate(over="ignore", invalid="ignore"):
        steps = np.maximum(1, np.rint(dt / period))
    if seq_delta is not None:
        steps[known] = seq_delta[known]
    if np.any(~np.isfinite(steps)):
        return None, None, "sampling_grid_unresolved"
    if seq_delta is not None and np.any(abs(dt[known] - steps[known] * period) > .15 * period):
        return None, None, "sequence_timestamp_conflict"

    # Fit through the elapsed duration so microsecond quantization does not bias
    # the effective rate and shift coherent FFT bins.
    elapsed_steps = float(steps.sum())
    effective_fs = elapsed_steps / (t[-1] - t[0])
    if not 120 < effective_fs <= 100_000:
        return None, None, "sampling_rate_out_of_range"
    if hint is not None and abs(effective_fs - hint) / hint > .02:
        return None, None, "source_rate_timestamp_conflict"
    if np.mean(abs(dt - steps / effective_fs) > .35 / effective_fs) > .10:
        return None, None, "sampling_grid_unresolved"
    return float(effective_fs), steps, None


def _observed_fundamental(values, fs, duration):
    if duration < 3 / FUNDAMENTAL_HZ:
        return None
    ac = values - values.mean(axis=0)
    column = ac[:, np.argmax(np.sum(ac * ac, axis=0))]
    weights = np.hanning(len(column))
    size = 1 << (8 * len(column) - 1).bit_length()
    magnitude = np.abs(np.fft.rfft(column * weights, n=size))
    lo = math.ceil(55 * size / fs)
    hi = math.floor(65 * size / fs)
    if hi - lo < 3:
        return None
    index = lo + int(np.argmax(magnitude[lo:hi + 1]))
    if not lo < index < hi or magnitude[index] <= max(1e-12, .1 * np.std(column) * weights.sum()):
        return None
    left, peak, right = magnitude[index - 1:index + 2]
    return float((index + .5 * (left - right) / (left - 2 * peak + right)) * fs / size)


def analyze_window(timestamps_ns, channels, start_ns: int, end_ns: int, *,
                   settings=HarmonicSettings(), source_rates=None, sequences=None,
                   wrapping_counter=False, trusted_times=None, segments=None) -> HarmonicResult:
    """Analyze [start_ns, end_ns). Optional per-row metadata uses None for unknown."""
    stamps = np.asarray(timestamps_ns, dtype=np.int64)
    values = np.asarray(channels, dtype=float)
    if end_ns <= start_ns or values.ndim != 2 or len(stamps) != len(values) or values.shape[1] == 0:
        raise ValueError("Invalid harmonic interval or channel array")
    selected = np.flatnonzero((stamps >= start_ns) & (stamps < end_ns))
    received = len(selected)
    reasons = []
    if np.any(np.diff(stamps[selected]) < 0):
        reasons.append("out_of_order")
    selected = selected[np.argsort(stamps[selected], kind="stable")]
    unique = np.r_[True, np.diff(stamps[selected]) > 0] if received else np.empty(0, dtype=bool)
    if received and not unique.all():
        duplicate_pos = np.flatnonzero(~unique)
        if not np.array_equal(values[selected[duplicate_pos]], values[selected[duplicate_pos - 1]]):
            reasons.append("conflicting_duplicates")
        else:
            reasons.append("duplicates")
    selected = selected[unique]
    count = len(selected)
    t = (stamps[selected] - start_ns).astype(float) / SECOND_NS
    values = values[selected]
    duration = (end_ns - start_ns) / SECOND_NS
    verified_grid = bool(segments is not None and count and all(segments[i] for i in selected))
    if not verified_grid and trusted_times is not None and any(trusted_times[i] is not None and not trusted_times[i] for i in selected):
        reasons.append("unverified_sample_clock")

    fs = expected = None
    coverage = None

    def invalid(reason):
        return HarmonicResult(start_ns, end_ns, fs, expected, received, count, coverage,
                              "invalid", tuple(reasons) + (reason,), "none")

    if count < 4 or not np.isfinite(values).all():
        return invalid("insufficient_or_nonfinite_samples")
    if "conflicting_duplicates" in reasons:
        return invalid("ambiguous_sample_values")
    if segments is not None and len({segments[i] for i in selected}) > 1:
        return invalid("multiple_clock_segments")
    rates = np.asarray(source_rates, dtype=float)[selected] if source_rates is not None else None
    if rates is not None and np.all(np.isfinite(rates)) and np.all(rates == rates[0]) and rates[0] > 0:
        expected = max(1, round(duration * rates[0]))
        coverage = min(1., count / expected)
    seq = np.asarray(sequences, dtype=float)[selected] if sequences is not None else None
    fs, steps, error = _sampling_intervals(t, rates, seq, wrapping_counter, settings.nominal_fs_hz)
    if error:
        return invalid(error)
    expected = max(1, round(duration * fs))
    coverage = min(1.0, count / expected)
    edge_gap = max(t[0], duration - t[-1])
    minimum = float(os.getenv("HARM_SV_MIN_COVERAGE", "0.70")) if verified_grid else settings.min_coverage
    if not .70 <= minimum <= 1 and verified_grid:
        raise ValueError("HARM_SV_MIN_COVERAGE must be 0.70..1")
    if coverage < minimum or count > expected + 1:
        return invalid("insufficient_coverage" if count <= expected + 1 else "inconsistent_coverage")
    if max(np.diff(t).max(), edge_gap) * fs > settings.max_gap_intervals + .05:
        return invalid("timestamp_discontinuity")
    if count < expected or np.any(steps > 1):
        reasons.append("missing_samples")
    if ((rates is None or not np.isfinite(rates).any())
            and (seq is None or not np.isfinite(seq).any())):
        ratio = settings.nominal_fs_hz / fs
        if ratio >= 1.95 and abs(ratio - round(ratio)) <= .02:
            reasons.append("ambiguous_uniform_rate")

    max_order = min(settings.max_order, int(fs * .4995 / FUNDAMENTAL_HZ), (count - 1) // 2)
    if max_order < 1:
        return invalid("fundamental_at_nyquist")
    orders = np.arange(1, max_order + 1)
    positions = (t - t[0]) * fs
    uniform = count == expected and np.max(abs(positions - np.arange(count))) <= .02
    harmonic_bins = orders * FUNDAMENTAL_HZ * count / fs
    coherent = np.max(abs(harmonic_bins - np.rint(harmonic_bins))) <= .01
    # A Hann window with one-bin spacing mixes adjacent orders.
    fft_weights = settings.weighting == "rect" or harmonic_bins[0] >= 1.99

    if uniform and coherent and fft_weights:
        weights = np.hanning(count + 1)[:-1] if settings.weighting == "hann" else np.ones(count)
        bins = np.rint(harmonic_bins).astype(int)
        centered = values - np.average(values, axis=0, weights=weights)
        coeff = (2 / weights.sum()) * np.fft.rfft(centered * weights[:, None], axis=0)[bins]
        coeff *= np.exp(-2j * np.pi * FUNDAMENTAL_HZ * orders * t[0])[:, None]
        method = "fft"
    else:
        angles = 2 * np.pi * FUNDAMENTAL_HZ * t[:, None] * orders
        design = np.column_stack((np.ones(count), np.cos(angles), np.sin(angles)))
        if settings.weighting == "hann":
            weights = np.sin(np.pi * t / duration)
            design *= weights[:, None]
            values_fit = values * weights[:, None]
        else:
            values_fit = values
        fitted, _, rank, singular = np.linalg.lstsq(design, values_fit, rcond=None)
        if rank != design.shape[1] or singular[0] > 100 * singular[-1]:
            return invalid("ill_conditioned_harmonic_fit")
        if coverage < settings.min_coverage:
            residual = np.linalg.norm(design @ fitted - values_fit,axis=0)
            signal = np.linalg.norm(values_fit-values_fit.mean(axis=0),axis=0)
            if np.any(residual > .10 * signal):
                return invalid("excessive_fit_residual")
        coeff = fitted[1:max_order + 1] - 1j * fitted[max_order + 1:]
        method = "least_squares"
        if not uniform and "missing_samples" not in reasons:
            reasons.append("nonuniform_timestamps")

    rms = np.abs(coeff) / math.sqrt(2)
    phase = np.angle(coeff, deg=True)
    floor = np.maximum(np.max(rms, axis=0) * 1e-6, np.finfo(float).eps)
    phase[rms <= floor] = np.nan
    fundamental = np.where(rms[0] > floor, rms[0], np.nan)
    if verified_grid and not np.isfinite(fundamental).all():
        return invalid("unresolved_fundamental")
    percent = 100 * rms / fundamental
    thd = 100 * np.linalg.norm(rms[1:], axis=0) / fundamental if max_order > 1 else np.full(values.shape[1], np.nan)
    observed = _observed_fundamental(values, fs, duration) if uniform else None
    return HarmonicResult(start_ns, end_ns, fs, expected, received, count, coverage,
                          "degraded" if reasons else "valid", tuple(reasons), method, max_order,
                          observed, rms, phase, percent, thd, relative_grid=verified_grid)


def channel_spectrum(result, index):
    """Serialize one channel identically for continuous and requested spectra."""
    def finite(number):
        return float(number) if math.isfinite(number) else None

    if not result.valid_orders:
        return {"orders": [], "thd_percent": None}
    return {
        "orders": [
            [order + 1, float(result.rms[order, index]), finite(result.phase_deg[order, index]),
             finite(result.percent[order, index])]
            for order in range(result.valid_orders)
        ],
        "thd_percent": finite(result.thd_percent[index]),
    }


def window_metadata(result):
    return {
        **({"relative_clock":"SV counter grid", "absolute_clock":"unverified PC anchor",
            "timestamp_origins":["SV_COUNTER_PC_ANCHOR_UNVERIFIED"]} if result.relative_grid else {}),
        # JSON integers in epoch nanoseconds cannot be represented exactly in browsers.
        "start_ns": str(result.start_ns), "end_ns": str(result.end_ns),
        "f0_hz": result.nominal_f0_hz, "observed_f0_hz": result.observed_f0_hz,
        "sampling_hz": result.effective_fs_hz, "received_samples": int(result.received_samples),
        "unique_samples": int(result.unique_samples), "expected_samples": result.expected_samples,
        "coverage": result.coverage, "quality": result.quality, "quality_reasons": list(result.reasons),
        "method": result.method, "valid_orders": result.valid_orders,
    }
