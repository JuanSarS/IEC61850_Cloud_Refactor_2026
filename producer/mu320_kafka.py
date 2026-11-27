"""Local-only Kafka integration for the Windows MU320 capture process."""
import json
import os
import queue
import socket
import threading
import time
from collections import Counter
from datetime import datetime, timezone

from .batching import SampleBatchBuffer, expand_message

MAX_KAFKA_BYTES = 16_000_000
PTP_SOURCE = "PTP_SOFTWARE_DERIVED_UNVERIFIED"


def _encode(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class Publisher:
    """Keep acquisition batches, Kafka envelopes and per-sample spool records separate."""

    def __init__(self, args, stop):
        self.a = args
        self.stop = stop
        self.q = queue.Queue(args.queue_batches)
        self.c = Counter()
        self.failure = None
        self.kafka = self._producer() if args.transport == "kafka" else None
        self.buffers = {}
        self.last_sample = {}
        self.inflight = {}
        self.already_spooled = set()
        self.component = f"mu320-{socket.gethostname()}-{os.getpid()}"
        self.metrics_at = time.monotonic()
        self.metrics_before = Counter()
        self.local = open(args.spool, "ab", buffering=1024 * 1024)
        self.t = threading.Thread(target=self.run, name="kafka-sender")
        self.t.start()

    def _producer(self):
        from confluent_kafka import Producer

        config = {
            "bootstrap.servers": self.a.target,
            "enable.idempotence": True,
            "acks": "all",
            "linger.ms": 5,
            "message.timeout.ms": 20000,
            "compression.type": "lz4",
            "message.max.bytes": MAX_KAFKA_BYTES,
            "queue.buffering.max.kbytes": 32768,
        }
        for option, env in (
            ("security.protocol", "KAFKA_SECURITY_PROTOCOL"),
            ("sasl.mechanism", "KAFKA_SASL_MECHANISM"),
            ("sasl.username", "KAFKA_USER"),
            ("sasl.password", "KAFKA_PASSWORD"),
            ("ssl.ca.location", "KAFKA_SSL_CA_LOCATION"),
        ):
            if os.getenv(env):
                config[option] = os.environ[env]
        return Producer(config)

    def spool(self, encoded):
        self.local.write(encoded + b"\n")
        self.c["spooled"] += 1

    def _spool_envelope(self, value):
        for sample in expand_message(json.loads(value)):
            self.spool(_encode(sample))

    def _fail(self, reason):
        self.failure = self.failure or reason
        self.stop.set()

    def _ack(self, error, _message, ticket):
        value, count = self.inflight.pop(ticket)
        if error is None:
            self.c["kafka_acks"] += count
            self.c["kafka_messages_acked"] += 1
        else:
            self.c["kafka_delivery_error"] += count
            if ticket not in self.already_spooled:
                self._spool_envelope(value)
            self._fail("Kafka delivery error")

    def _emit(self, topic, message, count):
        if self.failure:
            for sample in expand_message(message):
                self.spool(_encode(sample))
            return
        # Preparation uses the PC clock and retains each sample's original timestamps.
        message["producerKafkaEnqueueTime"] = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        value = _encode(message)
        if len(value) > MAX_KAFKA_BYTES - 1024:
            self.c["kafka_enqueue_error"] += count
            self._spool_envelope(value)
            self._fail("Kafka payload too large; reduce --batch-size")
            return
        deadline = time.monotonic() + 2
        ticket = object()
        while not self.failure:
            try:
                self.kafka.produce(
                    topic, key=str(message["MeasurePoint"]).encode(), value=value,
                    on_delivery=lambda error, msg: self._ack(error, msg, ticket),
                )
            except BufferError:
                self.kafka.poll(.05)
                if time.monotonic() < deadline:
                    continue
                self.c["kafka_buffer_full"] += count
                self._fail("Kafka queue full")
            except Exception as exc:
                self.c["kafka_enqueue_error"] += count
                self._fail(f"Kafka enqueue error ({type(exc).__name__})")
            else:
                self.inflight[ticket] = (value, count)
                self.c["kafka_enqueued"] += count
                self.c["kafka_messages_enqueued"] += 1
                self.kafka.poll(0)
                return
        self._spool_envelope(value)

    def _accept(self, record):
        if record.get("missingBefore") is not None:
            self.c["provisional_missing"] += record["missingBefore"]
        record["producerSentTime"] = datetime.now(timezone.utc).strftime("%Y/%m/%d %H:%M:%S.%f")
        record["producer_timestamp_source"] = "WINDOWS_SYSTEM_CLOCK_NOT_PTP"
        record["producer_enqueue_delay_us"] = max(0, (time.perf_counter_ns() - record.pop("_decoded_perf_ns")) // 1000)
        topic = self.a.topic if record["timestamp_source"] == PTP_SOURCE else self.a.unsynced_topic
        if self.kafka is None or not topic or self.failure:
            self.spool(_encode(record))
            return
        if topic not in self.buffers:
            self.buffers[topic] = SampleBatchBuffer(
                self.a.batch_size, lambda message, count: self._emit(topic, message, count),
            )
        self.last_sample[topic] = time.monotonic()
        self.buffers[topic].add(record)

    def _flush(self, *, final=False):
        now = time.monotonic()
        for topic, buffer in self.buffers.items():
            if final or self.failure or now - self.last_sample[topic] >= .35:
                buffer.flush()

    def _telemetry(self, active=True):
        if self.kafka is None or not self.a.observer_topic:
            return
        now = time.monotonic()
        elapsed = max(now - self.metrics_at, 1e-9)
        if active and elapsed < 1:
            return

        def rate(count):
            return round((self.c[count] - self.metrics_before[count]) / elapsed, 2)

        event = {
            "schema": "iec.activity.v1", "role": "producer", "component": self.component,
            "mode": "mu320-ptp", "active": active,
            "samples_per_s": rate("kafka_enqueued"),
            "captured_samples_per_s": rate("samples_received"),
            "kafka_messages_per_s": rate("kafka_messages_enqueued"),
            "acked_samples_per_s": rate("kafka_acks"),
            "samples_captured": self.c["samples_received"],
            "samples_offered": self.c["kafka_enqueued"],
            "samples_acked": self.c["kafka_acks"],
            "samples_spooled": self.c["spooled"],
            "delivery_errors": self.c["kafka_delivery_error"],
            "output_queue_dropped": self.c["output_queue_dropped"],
            "provisional_missing": self.c["provisional_missing"],
            "batch_size": self.a.batch_size,
            "time_utc": datetime.now(timezone.utc).isoformat(),
        }
        try:
            self.kafka.produce(self.a.observer_topic, key=self.component.encode(), value=_encode(event))
        except Exception:
            # Observability never changes the destination or persistence of waveform records.
            self.c["observer_enqueue_errors"] += 1
        self.metrics_at = now
        self.metrics_before = self.c.copy()

    def run(self):
        try:
            while True:
                try:
                    batch = self.q.get(timeout=.1)
                except queue.Empty:
                    batch = []
                if batch is None:
                    break
                for record in batch:
                    self._accept(record)
                if self.kafka is not None:
                    self.kafka.poll(0)
                    self._flush()
                    self._telemetry()
                self.local.flush()

            self._flush(final=True)
            if self.kafka is not None:
                self.kafka.flush(25)
                if self.inflight:
                    self.c["kafka_unconfirmed"] = len(self.inflight)
                    self.already_spooled.update(self.inflight)
                    for value, count in self.inflight.values():
                        self.c["kafka_unconfirmed_samples"] += count
                        self._spool_envelope(value)
                    self._fail("Kafka ACKs pendientes")
                self._telemetry(active=False)
                # Keep the outstanding tickets until flush/poll is over. Late callbacks
                # may confirm a record that was already placed in the manual spool.
                self.kafka.flush(2)
        except Exception as exc:
            self._fail(f"Publisher error ({type(exc).__name__})")
        finally:
            self.local.close()

    def submit(self, batch):
        if not batch:
            return
        self.c["samples_received"] += len(batch)
        try:
            self.q.put(batch, timeout=.2)
        except queue.Full:
            self.c["output_queue_dropped"] += len(batch)
            self._fail("Cola de salida saturada")

    def close(self):
        while self.t.is_alive():
            try:
                self.q.put(None, timeout=.2)
                break
            except queue.Full:
                pass
        self.t.join()
        while True:
            try:
                pending = self.q.get_nowait()
            except queue.Empty:
                break
            if pending:
                self.c["unprocessed_records"] += len(pending)
