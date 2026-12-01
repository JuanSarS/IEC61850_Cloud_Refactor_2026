from influxdb_client import Point

if __package__:
    from .common import phases, run_consumer, sample_timestamp
else:
    from common import phases, run_consumer, sample_timestamp


def process_storage(value, latency_ms):
    voltages, currents = phases(value)
    point = (Point("Measurements").tag("MeasurePoint", value["MeasurePoint"])
             .time(sample_timestamp(value)).field("latency_ms", latency_ms))
    for prefix, samples in (("V", voltages), ("I", currents)):
        for phase, sample in zip("ABC", samples):
            point.field(f"{prefix}_Phase{phase}", sample)
    for key in ("sampling_hz", "sample_rate_hz", "replay_sample_rate_hz"):
        if type(value.get(key)) in (int, float):
            point.field(key, float(value[key]))
    for key in ("sample_index", "replay_sample_index", "smpCnt", "smpSynch", "capture_timestamp_epoch_ns",
                "missing_before", "sample_timestamp_epoch_ns"):
        if type(value.get(key)) is int:
            point.field(key, value[key])
    for key in ("timestamp_validated", "ptpLocked"):
        if type(value.get(key)) is bool:
            point.field(key, value[key])
    for key in ("timestamp_origin", "timing_segment", "relative_clock_quality"):
        if isinstance(value.get(key), str):
            point.field(key, value[key])
    if "smpCnt" not in value and isinstance(value.get("sv_metadata"), dict):
        counter = value["sv_metadata"].get("smp_cnt")
        if isinstance(counter, int):
            point.field("smpCnt", counter)
    return point


if __name__ == "__main__":
    run_consumer("consumer", "storage", process_storage)
