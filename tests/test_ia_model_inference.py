import importlib.util
import os
import unittest
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
IA_APP_PATH = ROOT / "Cloud" / "IA-service" / "app.py"

# Harmonic list used when the model was trained.
HARMONIC_LIST = [3, 5, 7, 9, 11, 13, 15, 17, 21, 23, 27, 29, 31, 33]


def generate_three_phase_signal(fs=1000, duration_s=0.2, f0=60.0, harmonic_map=None):
    t = np.linspace(0.0, duration_s, int(fs * duration_s), endpoint=False)
    va = np.sin(2 * np.pi * f0 * t)
    vb = np.sin(2 * np.pi * f0 * t - 2 * np.pi / 3)
    vc = np.sin(2 * np.pi * f0 * t + 2 * np.pi / 3)

    harmonic_map = harmonic_map or {}
    for order, amplitude in harmonic_map.items():
        fh = order * f0
        va += amplitude * np.sin(2 * np.pi * fh * t)
        vb += amplitude * np.sin(2 * np.pi * fh * t - 2 * np.pi / 3)
        vc += amplitude * np.sin(2 * np.pi * fh * t + 2 * np.pi / 3)

    return t, va, vb, vc


def clarke_transform(va, vb, vc):
    alpha = (2.0 / 3.0) * (va - 0.5 * vb - 0.5 * vc)
    beta = (2.0 / 3.0) * (np.sqrt(3) / 2.0) * (vb - vc)
    return alpha, beta


def repeat_quarter_signal(signal, repeats=4):
    quarter_len = max(1, len(signal) // repeats)
    quarter = signal[:quarter_len]
    expanded = np.tile(quarter, repeats)
    return expanded[: len(signal)]


class IAModelInferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import tensorflow as _tf  # noqa: F401
        except Exception as exc:
            raise unittest.SkipTest(f"TensorFlow no disponible: {exc}")

        model_candidates = [
            ROOT / "Cloud" / "IA-service" / "harmonics_clarke_CNN_LSTM.h5",
            ROOT / "harmonics_clarke_CNN_LSTM.h5",
        ]
        model_path = next((p for p in model_candidates if p.exists()), None)
        if model_path is None:
            raise unittest.SkipTest("No se encontró un archivo .h5 del modelo para probar inferencia.")

        os.environ["MODEL_PATH"] = str(model_path)

        spec = importlib.util.spec_from_file_location("ia_app_test_module", IA_APP_PATH)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        module.load()
        cls.ia_app = module

    def test_predict_known_signal_detects_main_harmonics(self):
        # Signal with strong known harmonics.
        target_harmonics = {3: 0.45, 7: 0.25, 11: 0.18}
        _t, va, vb, vc = generate_three_phase_signal(harmonic_map=target_harmonics)
        alpha, beta = clarke_transform(va, vb, vc)

        # Use only one quarter of the signal and reconstruct by repeating it.
        alpha = repeat_quarter_signal(alpha)
        beta = repeat_quarter_signal(beta)

        payload = self.ia_app.PredictRequest(alpha=alpha.tolist(), beta=beta.tolist())
        out = self.ia_app.predict(payload)

        self.assertIn("predicted_amplitudes", out)
        preds = np.asarray(out["predicted_amplitudes"], dtype=float)

        self.assertEqual(preds.shape[0], len(HARMONIC_LIST))
        self.assertTrue(np.isfinite(preds).all())

        # At least 2 of the 3 injected harmonics should appear among top-5 predictions.
        top5_idx = np.argsort(preds)[-5:]
        top5_harmonics = {HARMONIC_LIST[i] for i in top5_idx}
        hits = len(top5_harmonics.intersection(set(target_harmonics.keys())))
        self.assertGreaterEqual(
            hits,
            2,
            msg=(
                f"Se esperaban al menos 2 armónicos objetivo en top-5. "
                f"Top-5={sorted(top5_harmonics)}"
            ),
        )

        # Soft accuracy check against expected vector.
        expected = np.array([target_harmonics.get(h, 0.0) for h in HARMONIC_LIST], dtype=float)
        mae = float(np.mean(np.abs(preds - expected)))

        print("\n[IA model] Componentes esperados vs obtenidos")
        for i, harmonic in enumerate(HARMONIC_LIST):
            print(
                f"  H{harmonic}: esperado={expected[i]:.4f} "
                f"obtenido={preds[i]:.4f}"
            )
        print(f"  MAE total={mae:.4f}")

        self.assertLess(mae, 0.25, msg=f"MAE demasiado alto para señal conocida: {mae:.4f}")


if __name__ == "__main__":
    unittest.main()
