import os
from collections import defaultdict, deque
from pathlib import Path
import numpy as np
from tensorflow.keras.models import load_model
from influxdb_client import Point
if __package__:
    from .common import run_consumer, parse_timestamp
else:
    from common import run_consumer, parse_timestamp

# Topic opcional dedicado para IA; si no existe usa default_topic desde common.py.
IA_TOPIC = os.getenv("IA_TOPIC")

# Carga de modelo IA local (.h5) en la carpeta del consumidor o ruta por variable de entorno.
MODEL_PATH = os.getenv(
    "IA_MODEL_PATH",
    str(Path(__file__).resolve().parent / "harmonics_clarke_CNN_LSTM.h5"),
)
MODEL = load_model(MODEL_PATH)

SAMPLE_RATE_HZ = float(os.getenv("SV_SAMPLE_RATE", "4800"))
FUNDAMENTAL_HZ = float(os.getenv("HARM_F0", "60"))
# Harmonic orders used by the IA model output vector.
HARMONIC_LIST = [3, 5, 7, 9, 11, 13, 15, 17, 21, 23, 27, 29, 31, 33]
MAX_ORDER = 50

CYCLE_SAMPLES = max(4, int(round(SAMPLE_RATE_HZ / FUNDAMENTAL_HZ)))
QUARTER_SAMPLES = max(1, CYCLE_SAMPLES // 4)

# Buffers por punto de medida para acumular 1/4 de ciclo (voltaje y corriente por separado).
V_AB_BUFFERS = defaultdict(lambda: deque(maxlen=QUARTER_SAMPLES))
I_AB_BUFFERS = defaultdict(lambda: deque(maxlen=QUARTER_SAMPLES))


# =========================================================
#               Función IA local
# =========================================================
def call_harmonic_model(alpha_window: np.ndarray, beta_window: np.ndarray):
    """
    Ejecuta inferencia local del modelo IA para una señal alpha/beta de 1 ciclo.
    """
    x = np.stack([alpha_window, beta_window], axis=1)[None, :, :]
    preds = MODEL.predict(x, verbose=0)[0]
    return np.asarray(preds, dtype=float)

def clarke(sA, sB, sC):
    sA, sB, sC = float(sA), float(sB), float(sC)
    phases = np.array([sA, sB, sC])
    b = np.array([
        [1, -0.5, -0.5],
        [0,  np.sqrt(3)/2, -np.sqrt(3)/2],
        [0.5, 0.5, 0.5]
    ])
    vectorab = (2/3) * np.dot(b, phases)
    return vectorab[0], vectorab[1], vectorab[2]

def _reconstruct_full_cycle_from_quarter(alpha_q: np.ndarray, beta_q: np.ndarray):
    """
    Reconstruye 1 ciclo completo desde un cuarto de ciclo en el plano alpha-beta,
    usando simetría cuadrantal:
    (a, b), (-a, b), (-a, -b), (a, -b)
    """
    cycle_alpha = np.concatenate([alpha_q, -alpha_q, -alpha_q, alpha_q])
    cycle_beta = np.concatenate([beta_q, beta_q, -beta_q, -beta_q])
    return cycle_alpha, cycle_beta


def _build_full_spectrum(preds: np.ndarray, max_order: int = MAX_ORDER) -> np.ndarray:
    """
    Convierte la salida parcial del modelo en un espectro 1..max_order,
    rellenando con 0 los órdenes no predichos y forzando amplitud no negativa.
    """
    spectrum = np.zeros(max_order, dtype=float)
    for idx, raw_val in enumerate(np.asarray(preds, dtype=float)):
        if idx < len(HARMONIC_LIST):
            order = int(HARMONIC_LIST[idx])
        else:
            order = int(idx + 1)
        if 1 <= order <= max_order:
            spectrum[order - 1] = max(0.0, float(raw_val))
    return spectrum


# =========================================================
#    process_fn → llamado por run_consumer (common.py)
# =========================================================
def process_ai(value, latency_ms):
    """
    value -> dict Kafka: {voltages, currents, timeStamp, MeasurePoint}
    Debe devolver un Influx Point (o lista de Points)
    """

    if "voltages" not in value and "currents" not in value:
        return None

    va = vb = vc = None
    ia = ib = ic = None
    if "voltages" in value and len(value["voltages"]) >= 3:
        va, vb, vc = value["voltages"][:3]
    if "currents" in value and len(value["currents"]) >= 3:
        ia, ib, ic = value["currents"][:3]

    measure = value.get("MeasurePoint", "unknown")
    ts_final = parse_timestamp(value["timeStamp"])

    # Agregar un punto por señal disponible (cada mensaje trae un solo punto instantáneo).
    if va is not None:
        alpha_v, beta_v, _zero_v = clarke(va, vb, vc)
        V_AB_BUFFERS[measure].append((float(alpha_v), float(beta_v)))

    if ia is not None:
        alpha_i, beta_i, _zero_i = clarke(ia, ib, ic)
        I_AB_BUFFERS[measure].append((float(alpha_i), float(beta_i)))

    # Se requiere al menos 1/4 de ciclo para estimar armónicos de ambas señales.
    if len(V_AB_BUFFERS[measure]) < QUARTER_SAMPLES or len(I_AB_BUFFERS[measure]) < QUARTER_SAMPLES:
        return None

    v_arr = np.asarray(V_AB_BUFFERS[measure], dtype=float)
    i_arr = np.asarray(I_AB_BUFFERS[measure], dtype=float)

    alpha_v_q = v_arr[:, 0]
    beta_v_q = v_arr[:, 1]
    alpha_i_q = i_arr[:, 0]
    beta_i_q = i_arr[:, 1]

    # Reconstrucción de ciclo completo desde 1/4 de ciclo por simetría cuadrantal.
    alpha_v_cycle, beta_v_cycle = _reconstruct_full_cycle_from_quarter(alpha_v_q, beta_v_q)
    alpha_i_cycle, beta_i_cycle = _reconstruct_full_cycle_from_quarter(alpha_i_q, beta_i_q)

    harmonics_v = _build_full_spectrum(call_harmonic_model(alpha_v_cycle, beta_v_cycle), max_order=MAX_ORDER)
    harmonics_i = _build_full_spectrum(call_harmonic_model(alpha_i_cycle, beta_i_cycle), max_order=MAX_ORDER)

    # ======================
    #   2) Crear Points (uno por armónico y señal)
    # ======================
    points = []

    for order in range(1, MAX_ORDER + 1):
        val = harmonics_v[order - 1]
        p = (
            Point("HarmonicEstimation")
            .tag("MeasurePoint", measure)
            .tag("signal", "voltages")
            .tag("order", str(order))
            .field("order_num", int(order))
            .field("amplitude", float(val))
            .field("latency_ms", float(latency_ms))
            .time(ts_final)
        )
        points.append(p)

    for order in range(1, MAX_ORDER + 1):
        val = harmonics_i[order - 1]
        p = (
            Point("HarmonicEstimation")
            .tag("MeasurePoint", measure)
            .tag("signal", "currents")
            .tag("order", str(order))
            .field("order_num", int(order))
            .field("amplitude", float(val))
            .field("latency_ms", float(latency_ms))
            .time(ts_final)
        )
        points.append(p)

    # Cada inferencia consume 1/4 de ciclo y se reinicia para la siguiente estimación.
    V_AB_BUFFERS[measure].clear()
    I_AB_BUFFERS[measure].clear()

    return points if points else None


# =========================================================
#                   MAIN
# =========================================================
if __name__ == "__main__":
    run_consumer(
        app_name="consumer_ai",
        consumer_group="ai_group",
        process_fn=process_ai,
        topic=IA_TOPIC,
    )
