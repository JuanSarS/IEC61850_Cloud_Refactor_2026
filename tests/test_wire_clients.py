import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from threading import Thread
import time

from confluent_kafka import Consumer, Producer, TopicPartition
from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS

from consumers.common import InfluxBatchWriter, build_connection
from producer.batching import expand_message
from sv_consumer_generic import KafkaOutput


def test_local_kafka_wire_formats_delivery_and_rejoin(monkeypatch):
    mock = Producer({"test.mock.num.brokers": 1})
    broker, = mock.list_topics(timeout=3).brokers.values()
    bootstrap = f"{broker.host}:{broker.port}"
    monkeypatch.setenv("KAFKA_BOOTSTRAP", bootstrap)
    monkeypatch.delenv("KAFKA_USER", raising=False)
    monkeypatch.delenv("KAFKA_PASSWORD", raising=False)
    config = build_connection("local-wire-test")
    config.update({"session.timeout.ms": 6000, "heartbeat.interval.ms": 500})
    topic = "local-test-samples"
    cursor = 0
    expected_sizes = []
    for size in (1, 10, 100, 480, 4800):
        output = KafkaOutput(bootstrap, topic, batch_size=size)
        count = size + 2 if size != 1 else 3
        for index in range(cursor, cursor + count):
            output.send({"sample_index": index, "MeasurePoint": "MP"})
        output.close()
        assert output.samples_acked == count and output.delivery_errors == 0
        cursor += count
        expected_sizes.extend([1, 1, 1] if size == 1 else [size, 2])

    received_sizes = []
    indices = []

    def consume_until(count, consumer):
        consumer.subscribe([topic])
        deadline = time.monotonic() + 15
        while len(received_sizes) < count and time.monotonic() < deadline:
            msg = consumer.poll(.25)
            if msg is None:
                continue
            assert msg.error() is None
            envelope = json.loads(msg.value())
            assert envelope["producerKafkaEnqueueTime"].endswith("+00:00")
            expanded = expand_message(envelope)
            received_sizes.append(len(expanded))
            indices.extend(row["sample_index"] for row in expanded)
        assert len(received_sizes) == count
        return msg

    first_consumer = Consumer(config)
    try:
        msg = consume_until(5, first_consumer)
        offset = TopicPartition(topic, msg.partition(), msg.offset() + 1, "fixture-checkpoint")
        first_consumer.commit(offsets=[offset], asynchronous=False)
        assert first_consumer.committed([offset], timeout=3)[0].metadata == "fixture-checkpoint"
    finally:
        first_consumer.close()

    second_consumer = Consumer(config)
    try:
        consume_until(len(expected_sizes), second_consumer)
    finally:
        second_consumer.close()
    assert received_sizes == expected_sizes
    assert indices == list(range(cursor))


def test_local_influx_http_batch_gzip_and_retry(monkeypatch):
    from consumers import common

    monkeypatch.setattr(common, "INFLUX_BUCKET", "fixture-bucket")
    monkeypatch.setattr(common, "INFLUX_ORG", "fixture-org")
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            compressed = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.path, self.headers.get("Content-Encoding"), gzip.decompress(compressed)))
            self.send_response(429 if len(requests) == 1 else 204)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            with InfluxDBClient(url=url, token="fixture", enable_gzip=True, timeout=2000) as client:
                with client.write_api(write_options=SYNCHRONOUS) as api:
                    writer = InfluxBatchWriter(api, logging.getLogger(__name__), sleep=lambda _: None)
                    writer.write([Point("fixture").field("value", 1).time(1),
                                  Point("fixture").field("value", 2).time(2)])
        finally:
            server.shutdown()
            thread.join(timeout=3)
    assert len(requests) == 2
    assert requests[0] == requests[1]
    path, encoding, body = requests[1]
    assert path.startswith("/api/v2/write?")
    assert encoding == "gzip"
    assert body.splitlines() == [b"fixture value=1i 1", b"fixture value=2i 2"]
