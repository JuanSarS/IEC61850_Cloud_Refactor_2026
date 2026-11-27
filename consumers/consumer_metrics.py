from datetime import datetime , timezone
from zoneinfo import ZoneInfo
import os
import json
import numpy as np
from influxdb_client import Point
from quixstreams import Application
from common import parse_timestamp, run_consumer
import pytz
import dotenv
tz = pytz.timezone("America/Bogota")

# ===========================
# Nuevo topic salida Clarke
# ===========================

# ==========================================
# Clarke transform
# ==========================================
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

# ================================================================
# Modificamos process_metrics para que también envíe a KAFKA
# ================================================================


def process_metrics(value, latency_ms):

    timeStamp = parse_timestamp(value["timeStamp"])
    measure = value["MeasurePoint"]

    va, vb, vc = value["voltages"]
    ia, ib, ic = value["currents"]

    alpha_v, beta_v, zero_v = clarke(va, vb, vc)
    alpha_i, beta_i, zero_i = clarke(ia, ib, ic)
   
    # ========================================
    # 3) Guardar en Influx (como antes)
    # ========================================
    return (
        Point("ClarkeMeasurements")
        .tag("MeasurePoint", measure)
        .field("alpha_v", float(alpha_v))
        .field("beta_v", float(beta_v))
        .field("zero_v", float(zero_v))
        .field("alpha_i", float(alpha_i))
        .field("beta_i", float(beta_i))
        .field("zero_i", float(zero_i))
        .field("latency_ms", float(latency_ms))
        .time(timeStamp)
    )


if __name__ == "__main__":
    run_consumer("metrics_consumer", "metrics", process_metrics)
