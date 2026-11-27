from math import sqrt

from influxdb_client import Point

if __package__:
    from .common import phases, run_consumer, sample_timestamp
else:
    from common import phases, run_consumer, sample_timestamp

SQRT_3_OVER_3 = sqrt(3) / 3


def clarke(sA, sB, sC):
    sA, sB, sC = float(sA), float(sB), float(sC)
    return (
        (2 / 3) * (sA - 0.5 * sB - 0.5 * sC),
        SQRT_3_OVER_3 * (sB - sC),
        (sA + sB + sC) / 3,
    )


def process_metrics(value, latency_ms):
    voltages, currents = phases(value)
    point = (Point("ClarkeMeasurements").tag("MeasurePoint", value["MeasurePoint"])
             .time(sample_timestamp(value)).field("latency_ms", latency_ms))
    for axis, voltage, current in zip(("alpha", "beta", "zero"), clarke(*voltages), clarke(*currents)):
        point.field(f"{axis}_v", voltage).field(f"{axis}_i", current)
    return point


if __name__ == "__main__":
    run_consumer("metrics_consumer", "metrics", process_metrics)
