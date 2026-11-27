import importlib.util
import math
import re
import sys
import types
import unittest
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
HARMONIC_CALC_PATH = ROOT / "Cloud" / "python-scripts" / "consumers" / "harmonic_calc.py"


class HarmonicCalcTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Stub minimal common module so harmonic_calc can be imported in isolation.
        common_stub = types.ModuleType("common")

        def parse_timestamp(raw_ts: str) -> str:
            return "2026-01-01T00:00:00.000000000Z"

        def run_consumer(*_args, **_kwargs):
            return None

        common_stub.parse_timestamp = parse_timestamp
        common_stub.run_consumer = run_consumer
        sys.modules["common"] = common_stub

        # Stub minimal influxdb_client.Point used by harmonic_calc.
        influx_stub = types.ModuleType("influxdb_client")

        class Point:
            def __init__(self, measurement: str):
                self.measurement = measurement
                self.tags = {}
                self.fields = {}
                self.ts = None

            def tag(self, key, value):
                self.tags[str(key)] = str(value)
                return self

            def field(self, key, value):
                self.fields[str(key)] = value
                return self

            def time(self, value):
                self.ts = value
                return self

            def to_line_protocol(self):
                tags = ",".join(f"{k}={v}" for k, v in sorted(self.tags.items()))
                fields = ",".join(f"{k}={v}" for k, v in sorted(self.fields.items()))
                head = self.measurement if not tags else f"{self.measurement},{tags}"
                if self.ts is None:
                    return f"{head} {fields}"
                return f"{head} {fields} {self.ts}"

        influx_stub.Point = Point
        sys.modules["influxdb_client"] = influx_stub

        spec = importlib.util.spec_from_file_location("harmonic_calc_test_module", HARMONIC_CALC_PATH)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        cls.harmonic_calc = module

    def test_compute_harmonics_detects_known_components(self):
        proc = self.harmonic_calc.HarmonicProcessor(
            f0=60.0,
            fs=4800.0,
            max_order=10,
            window_cycles=1.0,
            overlap=0.0,
        )

        n = proc.window_samples
        t = np.arange(n) / proc.fs

        # Fundamental + 3rd + 5th harmonic with known amplitudes.
        signal = (
            1.00 * np.sin(2 * np.pi * 60.0 * t)
            + 0.30 * np.sin(2 * np.pi * 180.0 * t)
            + 0.10 * np.sin(2 * np.pi * 300.0 * t)
        )

        amp, _phase = proc._compute_harmonics(signal)

        print("\n[HarmonicProcessor] Componentes esperados vs obtenidos")
        print(f"  H1 esperado=1.00 obtenido={amp[0]:.4f}")
        print(f"  H3 esperado=0.30 obtenido={amp[2]:.4f}")
        print(f"  H5 esperado=0.10 obtenido={amp[4]:.4f}")
        for i in range(len(amp)):
            print(f"  H{i+1}: {amp[i]:.4f}")

        self.assertAlmostEqual(amp[0], 1.0, delta=0.12)
        self.assertAlmostEqual(amp[2], 0.30, delta=0.08)
        self.assertAlmostEqual(amp[4], 0.10, delta=0.06)

    def test_process_harmonics_emits_points_and_expected_thd(self):
        # Replace global processor to make test deterministic.
        self.harmonic_calc.proc = self.harmonic_calc.HarmonicProcessor(
            f0=60.0,
            fs=4800.0,
            max_order=5,
            window_cycles=1.0,
            overlap=0.0,
        )

        n = self.harmonic_calc.proc.window_samples
        t = np.arange(n) / self.harmonic_calc.proc.fs

        measure = "MP_TEST"
        last_result = None

        va_window = []
        vb_window = []
        vc_window = []
        for i in range(n):
            # Balanced three-phase waveform: fundamental + known 3rd harmonic.
            va = math.sin(2 * math.pi * 60.0 * t[i]) + 0.25 * math.sin(2 * math.pi * 180.0 * t[i])
            vb = math.sin(2 * math.pi * 60.0 * t[i] - 2 * math.pi / 3) + 0.25 * math.sin(
                2 * math.pi * 180.0 * t[i] - 2 * math.pi / 3
            )
            vc = math.sin(2 * math.pi * 60.0 * t[i] + 2 * math.pi / 3) + 0.25 * math.sin(
                2 * math.pi * 180.0 * t[i] + 2 * math.pi / 3
            )
            va_window.append(va)
            vb_window.append(vb)
            vc_window.append(vc)
            value = {
                "timeStamp": "2026/01/01 00:00:00.000001",
                "MeasurePoint": measure,
                "voltages": [va, vb, vc],
            }
            last_result = self.harmonic_calc.process_harmonics(value, latency_ms=1.5)

        self.assertIsNotNone(last_result)
        expected_points = 3 * self.harmonic_calc.proc.max_order
        self.assertEqual(len(last_result), expected_points)

        def _thd_for(window):
            amp_ref, _phase_ref = self.harmonic_calc.proc._compute_harmonics(np.asarray(window, dtype=float))
            return (np.sqrt(np.sum(amp_ref[1:] ** 2)) / amp_ref[0]) * 100 if amp_ref[0] > 0 else 0.0

        expected_thd_by_phase = {
            "A": _thd_for(va_window),
            "B": _thd_for(vb_window),
            "C": _thd_for(vc_window),
        }

        obtained_thd_by_phase = {}

        # Validate THD in emitted points matches reference computation.
        for point in last_result:
            line = point.to_line_protocol()
            p = re.search(r",phase=([ABC]),", line)
            self.assertIsNotNone(p, msg=f"phase tag missing in line protocol: {line}")
            phase = p.group(1)
            m = re.search(r"THD_percent=([-+0-9eE.]+)", line)
            self.assertIsNotNone(m, msg=f"THD field missing in line protocol: {line}")
            thd = float(m.group(1))
            obtained_thd_by_phase.setdefault(phase, thd)
            self.assertAlmostEqual(thd, expected_thd_by_phase[phase], delta=1.0)

        print("\n[process_harmonics] THD esperado vs obtenido por fase")
        for phase in ["A", "B", "C"]:
            print(
                f"  Fase {phase}: esperado={expected_thd_by_phase[phase]:.4f}% "
                f"obtenido={obtained_thd_by_phase.get(phase, float('nan')):.4f}%"
            )

    def test_process_harmonics_stream_frame_by_frame_every_sample(self):
        # Simula flujo continuo a 4.8 kHz con ventana deslizante de 1 muestra de salto.
        fs = 4800.0
        proc = self.harmonic_calc.HarmonicProcessor(
            f0=60.0,
            fs=fs,
            max_order=5,
            window_cycles=1.0,
            overlap=1.0,
            window="rect",
        )
        self.harmonic_calc.proc = proc

        dt = 1.0 / fs
        total_samples = proc.window_samples * 2
        t = np.arange(total_samples) * dt

        emissions = []
        for i in range(total_samples):
            # Tres fases balanceadas con componente de 3er armónico.
            va = math.sin(2 * math.pi * 60.0 * t[i]) + 0.2 * math.sin(2 * math.pi * 180.0 * t[i])
            vb = math.sin(2 * math.pi * 60.0 * t[i] - 2 * math.pi / 3) + 0.2 * math.sin(
                2 * math.pi * 180.0 * t[i] - 2 * math.pi / 3
            )
            vc = math.sin(2 * math.pi * 60.0 * t[i] + 2 * math.pi / 3) + 0.2 * math.sin(
                2 * math.pi * 180.0 * t[i] + 2 * math.pi / 3
            )

            ts = f"2026/01/01 00:00:00.{int(round(i * dt * 1_000_000)):06d}"
            value = {
                "timeStamp": ts,
                "MeasurePoint": "MP_STREAM",
                "voltages": [va, vb, vc],
            }

            out = self.harmonic_calc.process_harmonics(value, latency_ms=0.2)
            if out is not None:
                emissions.append((i, out))

        # Con salto de 1 muestra, debe emitir desde que llena la ventana en adelante.
        expected_emissions = total_samples - proc.window_samples + 1
        self.assertEqual(len(emissions), expected_emissions)

        # La primera emisión ocurre exactamente al completar la primera ventana.
        first_idx, first_points = emissions[0]
        self.assertEqual(first_idx, proc.window_samples - 1)
        self.assertEqual(len(first_points), 3 * proc.max_order)

        # Cada emisión contiene los puntos completos por fase y orden.
        for idx, points in emissions:
            self.assertEqual(len(points), 3 * proc.max_order, msg=f"emisión incompleta en muestra {idx}")


if __name__ == "__main__":
    unittest.main()
