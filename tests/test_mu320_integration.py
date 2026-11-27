import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

import mu320_productor_windows_final as mu320
from producer.batching import expand_message
from producer.mu320_kafka import Publisher


class Kafka:
    def __init__(self, *, fail_data=False, defer_acks=False):
        self.fail_data = fail_data
        self.defer_acks = defer_acks
        self.pending = []
        self.outbox = []

    def produce(self, topic, *, key, value, on_delivery=None):
        self.outbox.append((topic, key, json.loads(value)))
        if on_delivery:
            self.pending.append(on_delivery)

    def poll(self, timeout):
        if self.defer_acks:
            return
        while self.pending:
            self.pending.pop(0)("simulated error" if self.fail_data else None, None)

    def flush(self, timeout):
        self.poll(timeout)
        return len(self.pending)


def _options(tmp_path, batch_size, **kwargs):
    values = dict(target="unused", topic="sv", unsynced_topic="", observer_topic="observer",
                  queue_batches=16, batch_size=batch_size, transport="kafka",
                  spool=tmp_path / "output.jsonl")
    values.update(kwargs)
    return SimpleNamespace(**values)


def _record(index, source):
    sample = (index, 2, index * 200_000, (1, 2, 3, 4), (11, 12, 13, 14), (0,) * 8, None, 1)
    ns = 1_790_000_000_000_000_000 + index * 200_000
    msg = mu320.make_message(sample, ns if source != "UNAVAILABLE_NO_PTP" else None, source, None, ns + 75)
    msg.update(ptpLocked=False, ptp_locked=False, sequence_state="CONTIGUOUS",
               missingBefore=0, _decoded_perf_ns=time.perf_counter_ns())
    return msg


def _read(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


def test_original_mu320_self_test():
    mu320.self_test()


@pytest.mark.parametrize("size", [1, 10, 100, 480, 4800])
def test_mu320_wire_format_order_envelope_counts_and_telemetry(tmp_path, monkeypatch, size):
    kafka = Kafka()
    monkeypatch.setattr(Publisher, "_producer", lambda _: kafka)
    opts = _options(tmp_path, size)
    pub = Publisher(opts, threading.Event())
    count = size + 2
    rows = [_record(i % 4800, "PTP_SOFTWARE_DERIVED_UNVERIFIED") for i in range(count)]
    snapshots = [{k: v for k, v in row.items() if k != "_decoded_perf_ns"} for row in rows]
    for i in range(0, count, 48):
        pub.submit(rows[i:i+48])
    pub.close()

    envelopes = [obj for topic, _, obj in kafka.outbox if topic == "sv"]
    assert [len(expand_message(obj)) for obj in envelopes] == ([1, 1, 1] if size == 1 else [size, 2])
    for envelope in envelopes:
        assert envelope["producerKafkaEnqueueTime"].endswith("+00:00")
    emitted = [sample for obj in envelopes for sample in expand_message(obj)]
    for actual, expected in zip(emitted, snapshots, strict=True):
        assert {key: actual[key] for key in expected} == expected
        assert actual["timestamp_validated"] is False and actual["ptpLocked"] is False
        assert actual["producer_enqueue_delay_us"] >= 0
    assert pub.c["kafka_acks"] == count
    assert pub.c["kafka_messages_acked"] == len(envelopes)
    assert not _read(opts.spool)
    final = [obj for topic, _, obj in kafka.outbox if topic == "observer"][-1]
    assert final["schema"] == "iec.activity.v1" and final["mode"] == "mu320-ptp"
    assert final["active"] is False and final["samples_acked"] == count


def test_mu320_separates_non_ptp_topic_and_preserves_missing_timestamp(tmp_path, monkeypatch):
    kafka = Kafka()
    monkeypatch.setattr(Publisher, "_producer", lambda _: kafka)
    pub = Publisher(_options(tmp_path, 10, unsynced_topic="untimed"), threading.Event())
    pub.submit([_record(0, "PTP_SOFTWARE_DERIVED_UNVERIFIED"),
                _record(1, "UNAVAILABLE_NO_PTP"),
                _record(2, "PC_CLOCK_SV_DERIVED_UNVERIFIED"),
                _record(3, "PTP_SOFTWARE_DERIVED_UNVERIFIED")])
    pub.close()
    topics = {topic: expand_message(obj) for topic, _, obj in kafka.outbox if topic != "observer"}
    assert [obj["smpCnt"] for obj in topics["sv"]] == [0, 3]
    assert [obj["smpCnt"] for obj in topics["untimed"]] == [1, 2]
    assert "timeStamp" not in topics["untimed"][0]
    assert topics["untimed"][0]["sample_timestamp_epoch_ns"] is None
    assert topics["untimed"][1]["timestamp_source"] == "PC_CLOCK_SV_DERIVED_UNVERIFIED"


@pytest.mark.parametrize("fault", ["delivery_error", "unconfirmed", "no_ptp", "null_transport"])
def test_mu320_spool_retains_one_logical_record_per_line(tmp_path, monkeypatch, fault):
    kafka = Kafka(fail_data=fault == "delivery_error", defer_acks=fault == "unconfirmed")
    monkeypatch.setattr(Publisher, "_producer", lambda _: kafka)
    opts = _options(tmp_path, 10, transport="null" if fault == "null_transport" else "kafka")
    pub = Publisher(opts, threading.Event())
    source = "UNAVAILABLE_NO_PTP" if fault == "no_ptp" else "PTP_SOFTWARE_DERIVED_UNVERIFIED"
    pub.submit([_record(0, source), _record(1, source)])
    pub.close()
    rows = _read(opts.spool)
    assert [row["smpCnt"] for row in rows] == [0, 1]
    assert all(row["timestamp_source"] == source for row in rows)
    assert all("samples" not in row and row["timestamp_validated"] is False for row in rows)
    assert pub.c["kafka_acks"] == 0 and pub.c["spooled"] == 2
    assert bool(pub.failure) == (fault in {"delivery_error", "unconfirmed"})


def test_mu320_lz4_batch_and_telemetry_on_loopback_kafka(tmp_path, monkeypatch):
    from confluent_kafka import Consumer, Producer

    for name in ("KAFKA_SECURITY_PROTOCOL", "KAFKA_SASL_MECHANISM", "KAFKA_USER",
                 "KAFKA_PASSWORD", "KAFKA_SSL_CA_LOCATION"):
        monkeypatch.delenv(name, raising=False)
    mock = Producer({"test.mock.num.brokers": 1})
    broker, = mock.list_topics(timeout=3).brokers.values()
    target = f"{broker.host}:{broker.port}"
    opts = _options(tmp_path, 10, target=target, unsynced_topic="untimed")
    pub = Publisher(opts, threading.Event())
    pub.submit([_record(0, "PTP_SOFTWARE_DERIVED_UNVERIFIED"),
                _record(1, "UNAVAILABLE_NO_PTP"),
                _record(2, "PTP_SOFTWARE_DERIVED_UNVERIFIED")])
    pub.close()
    assert pub.failure is None and pub.c["kafka_acks"] == 3

    consumer = Consumer({"bootstrap.servers": target, "group.id": "mu320-loopback",
                         "auto.offset.reset": "earliest", "enable.auto.commit": False})
    received = {}
    try:
        consumer.subscribe(["sv", "untimed", "observer"])
        deadline = time.monotonic() + 10
        while len(received) < 3 and time.monotonic() < deadline:
            message = consumer.poll(.25)
            if message is not None:
                assert not message.error()
                received[message.topic()] = json.loads(message.value())
    finally:
        consumer.close()
    assert set(received) == {"sv", "untimed", "observer"}
    assert [sample["smpCnt"] for sample in expand_message(received["sv"])] == [0, 2]
    assert "timeStamp" not in expand_message(received["untimed"])[0]
    assert received["observer"]["schema"] == "iec.activity.v1" and not received["observer"]["active"]
