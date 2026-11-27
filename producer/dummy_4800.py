"""LOCAL-ONLY synthetic waveform: exact logical 4,800 samples/s, one Kafka JSON per sample.
The publication rate and Kafka consumption rate must be measured; Python/Windows and
Internet delivery cannot provide hard real-time guarantees.
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import math
import time
import uuid

RATE_HZ = 4800
F0_HZ = 60.0
MEASURE_POINT = "MOCK_GE_MU_4800"


def sample_at(index: int, scenario: str = "mixed", *, start_utc=None) -> dict:
    """One balanced 60 Hz three-phase sample with optional harmonics and phase-A fault.

    Timestamps represent synthetic *sampling instants* (not verified PTP/GNSS time).
    source_type/is_test/MeasurePoint prevent confusion with physical measurements.
    """
    if index < 0 or scenario not in ("fault", "harmonics", "mixed"):
        raise ValueError('index/scenario invalid')
    t = index / RATE_HZ
    t0 = start_utc or datetime(2026, 1, 1, tzinfo=timezone.utc)
    ts = t0 + timedelta(seconds=t)
    phases = (0, -2 * math.pi / 3, 2 * math.pi / 3)
    harmonics = scenario in ("harmonics", "mixed")
    fault = scenario in ("fault", "mixed") and 2.0 <= t < 2.25
    def waveform(amp, phase):
        fundamental = math.sin(2 * math.pi * F0_HZ * t + phase)
        # Characteristic 5th and 7th harmonics, independent from the 60 Hz fundamental.
        extra = (0.10 * math.sin(5 * (2 * math.pi * F0_HZ * t + phase))
                 + 0.05 * math.sin(7 * (2 * math.pi * F0_HZ * t + phase))) if harmonics else 0.0
        return amp * (fundamental + extra)
    v = [waveform(120.0, phase) for phase in phases]
    i = [waveform(5.0, phase) for phase in phases]
    if fault:  # Fault-like demonstration ONLY. Not an IEC 60255 / validated short circuit.
        v[0] *= 0.25  # Phase A sag
        i[0] *= 3.0   # Phase A overcurrent
    return {
        "timeStamp": ts.astimezone(ZoneInfo('America/Bogota')).strftime('%Y/%m/%d %H:%M:%S.%f'),
        "producerSentTime": datetime.now(timezone.utc).strftime('%Y/%m/%d %H:%M:%S.%f'),
        "message_id": f"mock-{uuid.uuid4().hex}",
        "MeasurePoint": MEASURE_POINT,
        "voltages": v,
        "currents": i,
        "source_type": "synthetic_dummy_4800",
        "is_test": True,
        "sample_index": index,
        "sample_rate_hz": RATE_HZ,
        "nominal_frequency_hz": F0_HZ,
        "scenario": scenario,
        "mock_event_active": fault,
        "timestamp_origin": "synthetic_clock_not_ptp",
    }


def run_dummy_4800(output, duration: float = 10.0, scenario: str = "mixed") -> dict:
    """Pace in small bursts for 4,800 *logical* samples/s. Fail if rate not met.

    The API only reports successful enqueue. KafkaOutput.close() independently checks
    that messages were acknowledged or reports delivery failures.
    """
    if output is None:
        raise SystemExit('--dummy-4800 requires --kafka-bootstrap')
    if not (0.1 <= duration <= 1800):
        raise SystemExit('duration must be between 0.1 and 1800 seconds')
    total = int(round(duration * RATE_HZ))
    if total <= 0:
        raise SystemExit('invalid sample count')
    start_utc = datetime.now(timezone.utc)
    started = time.perf_counter()
    count = 0
    print(f'[LOCAL MOCK] rate={RATE_HZ} logical samples/s, count={total}, scenario={scenario}, point={MEASURE_POINT}')
    while count < total:
        elapsed = time.perf_counter() - started
        # Work in 5ms bursts so Windows scheduling jitter does not require 208us sleeps.
        due = min(total, max(count, int((elapsed + 0.005) * RATE_HZ)))
        if due == count:
            time.sleep(0.001)
            continue
        while count < due:
            output.send(sample_at(count, scenario, start_utc=start_utc))
            count += 1
    elapsed = time.perf_counter() - started
    rate = count / elapsed
    result = {'samples_offered': count, 'elapsed_s': round(elapsed, 3), 'offered_samples_per_s': round(rate, 1), 'nominal_sample_rate_hz': RATE_HZ, 'scenario': scenario}
    print('[LOCAL MOCK] ' + str(result))
    # 3% tolerance on total throughput, reflecting non-hard-realtime operating system.
    if rate < 0.97 * RATE_HZ:
        raise RuntimeError(f'4800 samples/s NOT sustained at producer: {rate:.1f}/s. Check local CPU and Kafka connection.')
    return result
