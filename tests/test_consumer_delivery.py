import json
import logging
from threading import Event

from confluent_kafka import TopicPartition
from influxdb_client.rest import ApiException
import pytest

from consumers import common
from consumers.common import BufferedDelivery, InfluxBatchWriter, _consume, latency_for
from consumers.consumer_metrics import clarke, process_metrics
from consumers.consumer_storage import process_storage
from consumers.harmonic_calc import HarmonicProcessor
from producer.batching import SampleBatchBuffer
from signal_processing.timestamps import rfc3339, timestamp_ns

LOG = logging.getLogger(__name__)
START = timestamp_ns("2026-01-01T00:00:00Z")


def sample(index, point="MP"):
    return {
        "timeStamp": rfc3339(START + round(index / 4800 * 1e9)),
        "MeasurePoint": point, "sample_index": index, "sample_rate_hz": 4800,
        "voltages": [7, -2, -3], "currents": [.4, -.3, .7],
    }


class Message:
    def __init__(self, partition, offset, samples):
        self.partition_id = partition
        self.offset_id = offset
        if len(samples) == 1:
            self.payload = samples[0]
        else:
            self.payload = {"schema": "iec61850.samples.batch.v1", "samples": samples,
                            "sample_count": len(samples)}
        self.payload = json.dumps(self.payload).encode()

    def value(self):
        return self.payload

    def partition(self):
        return self.partition_id

    def offset(self):
        return self.offset_id

    def timestamp(self):
        return 1, START // 1_000_000

    def error(self):
        return None


class Kafka:
    def __init__(self, events):
        self.events = events
        self.checkpoints = {}
        self.commit_error = None

    def commit(self, *, offsets, asynchronous):
        assert asynchronous is False
        self.events.append(("commit", [(part.partition, part.offset) for part in offsets]))
        if self.commit_error:
            raise self.commit_error
        self.checkpoints.update({part.partition: part for part in offsets})
        return offsets

    def committed(self, partitions, timeout):
        return [self.checkpoints.get(part.partition, part) for part in partitions]


class Influx:
    def __init__(self, events, statuses=()):
        self.events = events
        self.statuses = iter(statuses)
        self.points = {}

    def write(self, *, bucket, org, record):
        self.events.append(("write", len(record)))
        status = next(self.statuses, 200)
        if status == 429:
            raise ApiException(status=status)
        for point in record:
            self.points[(point._name, tuple(sorted(point._tags.items())), point._time)] = point._fields.copy()
        if status != 200:
            # Model a committed write whose HTTP response was lost.
            raise ApiException(status=status)


def new_delivery(client, influx, process=process_storage, *, factory=None, chunk=2000, attempts=2):
    writer = InfluxBatchWriter(influx, LOG, chunk_size=chunk, attempts=attempts, sleep=lambda _: None)
    delivery = BufferedDelivery(client, writer, process, LOG, "samples", "storage", processor_factory=factory)
    delivery.assign(client, [TopicPartition("samples", 0), TopicPartition("samples", 1)])
    return delivery


def test_retries_chunks_and_commits_each_partition_only_after_all_writes():
    events = []
    kafka = Kafka(events)
    influx = Influx(events, statuses=[429, 200, 200, 200])
    delivery = new_delivery(kafka, influx, chunk=3)
    delivery.add(Message(0, 3, [sample(0), sample(1)]), START + 20_000_000)
    delivery.add(Message(1, 8, [sample(2), sample(3)]), START + 20_000_000)
    delivery.add(Message(0, 4, [sample(4)]), START + 20_000_000)
    assert events == []
    delivery.flush(1.0)
    assert events == [("write", 3), ("write", 3), ("write", 3), ("write", 2),
                      ("commit", [(0, 5), (1, 9)])]
    assert delivery.total_processed == delivery.total_sample_points == 5
    assert delivery.total_messages == 3 and delivery.pending_samples == 0


def test_write_failure_holds_offsets_and_replay_deduplicates_persisted_chunks():
    events = []
    kafka = Kafka(events)
    influx = Influx(events, statuses=[200, 503, 503, 200, 200])
    message = Message(0, 19, [sample(0), sample(1), sample(2)])
    delivery = new_delivery(kafka, influx, chunk=2)
    delivery.add(message, START + 10_000_000)
    with pytest.raises(RuntimeError, match="InfluxDB write failed"):
        delivery.flush(1.0)
    assert not kafka.checkpoints
    assert delivery.total_processed == 0
    encoded_before = set(influx.points)

    delivery = new_delivery(kafka, influx, chunk=2)
    delivery.add(message, START + 12_000_000)
    delivery.flush(2.0)
    assert set(influx.points) == encoded_before
    assert len(influx.points) == 4
    assert kafka.checkpoints[0].offset == 20


def test_kafka_commit_failure_replays_persisted_sample():
    events = []
    influx, kafka = Influx(events), Kafka(events)
    kafka.commit_error = RuntimeError("interrupted")
    message = Message(1, 4, [sample(1)])
    delivery = new_delivery(kafka, influx)
    delivery.add(message, START)
    with pytest.raises(RuntimeError, match="interrupted"):
        delivery.flush(1.0)
    assert kafka.checkpoints == {}
    assert len(influx.points) == 2

    kafka.commit_error = None
    delivery = new_delivery(kafka, influx)
    delivery.add(message, START)
    delivery.flush(1.0)
    assert len(influx.points) == 2
    assert kafka.checkpoints[1].offset == 5


def test_malformed_samples_accounted_and_unexpected_processing_error_propagates():
    events = []
    influx, kafka = Influx(events), Kafka(events)
    delivery = new_delivery(kafka, influx)
    invalid = sample(2)
    invalid["voltages"] = ["NaN", 1, 2]
    delivery.add(Message(0, 0, [sample(0), invalid, None, sample(3)]), START)
    delivery.flush(1.0)
    rejects, = [fields for (measurement, *_), fields in influx.points.items() if measurement == "ingestion_rejections"]
    assert json.loads(rejects["details"]) == [[1, "invalid_phase_values"], [2, "sample_is_not_an_object"]]
    assert delivery.total_processed == 2 and delivery.total_rejected == 2
    assert kafka.checkpoints[0].offset == 1

    def fail_processing(*_):
        raise RuntimeError("unexpected")

    broken = new_delivery(kafka, influx, fail_processing)
    with pytest.raises(RuntimeError, match="unexpected"):
        broken.add(Message(0, 1, [sample(4)]), START)
    assert kafka.checkpoints[0].offset == 1


def test_harmonic_checkpoint_survives_rejoin_and_replays_open_window():
    events = []
    influx, kafka = Influx(events), Kafka(events)

    def factory(checkpoint):
        return HarmonicProcessor(checkpoint=checkpoint)

    first = Message(0, 0, [sample(i) for i in range(1000)])
    second = Message(0, 1, [sample(i) for i in range(1000, 1980)])
    delivery = new_delivery(kafka, influx, factory=factory)
    delivery.add(first, START + 200_000_000)
    delivery.flush(1.0)
    assert kafka.checkpoints[0].offset == 0  # Only part of this batch forms the next window.
    assert kafka.checkpoints[0].metadata.startswith(common.CHECKPOINT_PREFIX)
    first_spectra = {key for key in influx.points if key[0] == "HarmonicSpectra"}
    assert len(first_spectra) == 6

    delivery = new_delivery(kafka, influx, factory=factory)
    delivery.add(first, START + 600_000_000)
    delivery.add(second, START + 600_000_000)
    delivery.flush(2.0)
    assert kafka.checkpoints[0].offset == 1
    spectrum_write_count = len([key for key in influx.points if key[0] == "HarmonicSpectra"])
    assert spectrum_write_count == 12
    assert delivery.partitions[0].processor.late_samples == 0


def test_shutdown_flushes_small_batch_without_polling_during_write():
    events = []
    stop = Event()

    class PollingKafka(Kafka):
        def subscribe(self, topics, **callbacks):
            assert topics == ["samples"]
            callbacks["on_assign"](self, [TopicPartition("samples", 0)])

        def poll(self, timeout):
            events.append(("poll", timeout))
            stop.set()
            return Message(0, 9, [sample(0)])

    influx, kafka = Influx(events), PollingKafka(events)
    delivery = new_delivery(kafka, influx)
    _consume(kafka, delivery, stop, lambda _: None, batch_samples=1000, batch_seconds=.2)
    assert [action for action, _ in events] == ["poll", "write", "commit"]
    assert kafka.checkpoints[0].offset == 10


def test_rebalance_discards_unwritten_revoked_partition_only():
    events = []
    kafka, influx = Kafka(events), Influx(events)
    delivery = new_delivery(kafka, influx)
    delivery.add(Message(0, 1, [sample(0)]), START)
    delivery.add(Message(1, 2, [sample(1)]), START)
    delivery.revoke(kafka, [TopicPartition("samples", 0)])
    delivery.flush(1.0)
    assert events[-1] == ("commit", [(1, 3)])
    assert all(key[2] != START for key in influx.points)


def test_signed_latency_nanoseconds_and_legacy_timezone():
    raw = "2025/12/31 19:00:00.000000009"
    assert timestamp_ns(raw) == START + 9
    assert common.parse_timestamp(raw) == "2026-01-01T00:00:00.000000009Z"
    value = {"timeStamp": raw, "producerSentTime": "2026/01/01 00:00:00.003000001"}
    latency, origin, age = latency_for(value, None, START + 1_000_001)
    assert latency == -2.0 and age == 0.999992
    assert origin == "producer_sample_preparation"
    assert latency_for(value, START, START + 1_000_000)[:2] == (1.0, "producer_kafka_enqueue")
    assert timestamp_ns("2025-12-31T19:00:00.000000009-05:00") == START + 9


def test_batch_retry_keeps_pending_samples_after_backpressure():
    produced = []

    def emit(obj, count):
        if not produced:
            produced.append(None)
            raise BufferError("queue full")
        produced.append((obj, count))

    batch = SampleBatchBuffer(10, emit)
    batch.add(sample(0))
    batch.add(sample(1))
    with pytest.raises(BufferError):
        batch.flush()
    assert [item["sample_index"] for item in batch.pending] == [0, 1]
    batch.flush()
    assert batch.pending == []
    assert produced[-1][1] == 2
    assert [item["sample_index"] for item in produced[-1][0]["samples"]] == [0, 1]


def test_clarke_preserves_equations_and_signed_latency():
    alpha, beta, zero = clarke(7, -2, -3)
    assert (alpha, beta, zero) == pytest.approx((19/3, 3**.5/3, 2/3))
    result = process_metrics(sample(0), -1.25).to_line_protocol()
    assert "latency_ms=-1.25" in result
    assert result.endswith(str(START))


def test_single_sample_retry_does_not_drop_next_sample():
    sent = []
    failures = iter([True, False, False])

    def emit(message, count):
        if next(failures):
            raise BufferError
        sent.append((message["sample_index"], count))

    batch = SampleBatchBuffer(1, emit)
    with pytest.raises(BufferError):
        batch.add(sample(0))
    batch.add(sample(1))
    assert sent == [(0, 1), (1, 1)]
