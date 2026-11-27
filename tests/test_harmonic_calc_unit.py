import json
import math

import numpy as np
import pytest

from consumers.harmonic_calc import HarmonicProcessor
from signal_processing.harmonics import HarmonicSettings, analyze_window
from signal_processing.timestamps import rfc3339, timestamp_ns

START = timestamp_ns("2026-01-01T00:00:00Z")
END = START + 200_000_000
ORDERS = {2: .04, 5: .10, 7: .05, 11: .03, 13: .02}


def waveforms(fs=4800, orders=ORDERS, *, balanced=False, seconds=.2, f0=60):
    times = np.arange(round(fs * seconds)) / fs
    phase = np.array([0, -2 * np.pi / 3, 2 * np.pi / 3] * 2)
    gain = np.array([120, 120, 120, 5, 5, 5] if balanced else [120, 85, 140, 5, 3, 8])
    theta = 2 * np.pi * f0 * times[:, None] + phase
    values = np.cos(theta) + sum(scale * np.cos(order * theta) for order, scale in orders.items())
    return START + np.rint(times * 1e9).astype(np.int64), values * gain, gain


@pytest.mark.parametrize("fs,balanced", [(4800, True), (3600, False), (4510, False), (2450, True)])
def test_sampling_rms_and_thd_at_multiple_rates(fs, balanced):
    times, six_channels, gain = waveforms(fs, balanced=balanced)
    result = analyze_window(times, six_channels, START, END)
    assert result.quality == "valid"
    assert result.method == "fft"
    assert result.received_samples == result.expected_samples == fs // 5
    assert result.effective_fs_hz == pytest.approx(fs, rel=2e-6)
    assert result.nominal_f0_hz == 60
    assert result.observed_f0_hz == pytest.approx(60, abs=.05)
    assert result.valid_orders == min(25, math.ceil(fs / 120) - 1)
    expected = gain / math.sqrt(2)
    np.testing.assert_allclose(result.rms[0], expected, rtol=2e-6)
    for order, scale in ORDERS.items():
        np.testing.assert_allclose(result.rms[order - 1], expected * scale, rtol=2e-6)
        np.testing.assert_allclose(result.percent[order - 1], scale * 100, atol=.001)
    np.testing.assert_allclose(result.thd_percent, 100 * math.sqrt(sum(a*a for a in ORDERS.values())), atol=.001)
    assert result.phase_deg[0] == pytest.approx([0, -120, 120, 0, -120, 120], abs=.001)


def test_pure_sine_and_nyquist_order_excluded():
    times, values, _ = waveforms(3600, {})
    result = analyze_window(times, values, START, END, settings=HarmonicSettings(max_order=50))
    assert result.valid_orders == 29
    assert result.thd_percent == pytest.approx(np.zeros(6), abs=.00001)
    assert np.isnan(result.phase_deg[1:]).all()


def test_loss_duplicates_disorder_and_counter_wrap():
    times, values, _ = waveforms()
    sequence = np.arange(len(times))
    indices = np.flatnonzero(sequence % 9 != 4)
    indices[1], indices[2] = indices[2], indices[1]
    indices = np.insert(indices, 21, indices[21])
    counters = (sequence + 4700) % 4800
    result = analyze_window(
        times[indices], values[indices], START, END,
        source_rates=[4800] * len(indices), sequences=counters[indices], wrapping_counter=True,
    )
    assert result.quality == "degraded" and result.method == "least_squares"
    assert {"missing_samples", "duplicates", "out_of_order"} <= set(result.reasons)
    assert result.unique_samples == len(indices) - 1
    assert result.effective_fs_hz == pytest.approx(4800, rel=2e-6)
    assert result.coverage == pytest.approx(8/9, abs=.002)
    assert result.thd_percent[0] == pytest.approx(12.41, abs=.01)


def test_3600_observed_samples_are_not_a_3600_sample_rate():
    times, values, _ = waveforms()
    seq = np.arange(len(times))
    keep = seq % 4 != 2
    result = analyze_window(times[keep], values[keep], START, END, sequences=seq[keep])
    assert result.quality == "invalid"
    assert result.effective_fs_hz == pytest.approx(4800, rel=2e-6)
    assert result.expected_samples == 960 and result.unique_samples == 720
    assert result.coverage == .75 and result.rms is None


@pytest.mark.parametrize("condition", ["truncated", "long_gap", "conflicting_duplicate", "bad_rate"])
def test_invalid_windows(condition):
    times, values, _ = waveforms()
    rates = None
    if condition == "truncated":
        times, values = times[:200], values[:200]
    elif condition == "long_gap":
        keep = np.r_[0:450, 480:960]
        times, values = times[keep], values[keep]
    elif condition == "conflicting_duplicate":
        times = np.r_[times, times[0]]
        values = np.concatenate([values, values[:1] * .8])
    else:
        rates = [3600] * len(times)
    result = analyze_window(times, values, START, END, source_rates=rates)
    assert result.quality == "invalid"
    assert result.rms is None and result.valid_orders == 0


def test_explicit_unverified_clock_and_nonuniform_fitting():
    times, _, gains = waveforms()
    jitter = np.rint(np.sin(np.arange(len(times)) / 13) * 15_000).astype(np.int64)
    times += jitter
    theta = 2 * np.pi * 60 * (times - START) / 1e9
    values = gains * (np.cos(theta) + .2 * np.cos(7 * theta))[:, None]
    result = analyze_window(times, values, START, END, source_rates=[4800.] * len(times),
                            trusted_times=[False] * len(times))
    assert result.quality == "degraded" and result.method == "least_squares"
    assert "unverified_sample_clock" in result.reasons
    np.testing.assert_allclose(result.thd_percent, 20, atol=.001)


def test_non_nominal_fundamental_reported_without_retuning_orders():
    times, values, _ = waveforms(4800, {}, f0=59)
    result = analyze_window(times, values, START, END)
    assert result.nominal_f0_hz == 60
    assert result.observed_f0_hz == pytest.approx(59, abs=.05)


def test_stream_emits_compact_channel_windows_with_overlap():
    times, values, _ = waveforms(seconds=.323)
    proc = HarmonicProcessor(HarmonicSettings(window_cycles=6, overlap=.5))
    points = []
    for i, (stamp, row) in enumerate(zip(times, values)):
        points.extend(proc({"timeStamp": rfc3339(stamp), "MeasurePoint": "MP",
                            "voltages": row[:3], "currents": row[3:], "sample_index": i}, 2.0, i // 100))

    first = [p for p in points if p._time == START + 100_000_000]
    assert len(first) == 6
    assert len(points) == 5 * 6
    assert {p._time for p in points} == {START + ns for ns in range(100_000_000, 301_000_000, 50_000_000)}
    assert {p._name for p in points} == {"HarmonicSpectra"}
    for point in first:
        assert "order=" not in point.to_line_protocol()
        record = json.loads(point._fields["spectrum"])
        assert record["quality"] == "valid"
        assert len(record["orders"]) == 25
        assert record["thd_percent"] == pytest.approx(12.41, abs=.01)
        assert point._fields["window_start_ns"] == START
    assert 0 < proc.next_offset(17) < 17


def test_single_signal_harmonics_one_cycle():
    times, wave, _ = waveforms(4800, {3: .25}, seconds=.025, balanced=True)
    settings = HarmonicSettings(window_cycles=1, max_order=5)
    aligned_start = (START // settings.hop_ns + 1) * settings.hop_ns
    times += aligned_start - START
    proc = HarmonicProcessor(settings)
    points = []
    for stamp, row in zip(times, wave):
        points.extend(proc({"timeStamp": rfc3339(stamp), "MeasurePoint": "V_ONLY", "voltages": row[:3]}, 1.5))
    assert len(points) == 3
    assert [json.loads(p._fields["spectrum"])["thd_percent"] for p in points] == pytest.approx([25] * 3)


def test_ambiguous_uniform_fixed_decimation_is_marked():
    times, wave, _ = waveforms()
    result = analyze_window(times[::2], wave[::2], START, END)
    assert result.quality == "degraded"
    assert "ambiguous_uniform_rate" in result.reasons
