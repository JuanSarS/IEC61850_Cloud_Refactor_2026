import json
import logging
import math
import os
import signal
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Event

from confluent_kafka import Consumer, KafkaError, KafkaException, TopicPartition
from dotenv import load_dotenv
from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS
from influxdb_client.rest import ApiException
from urllib3.exceptions import HTTPError

from signal_processing.timestamps import rfc3339, timestamp_ns

load_dotenv("configpy.env")

KAFKA_TOPIC = os.getenv("default_topic")
KAFKA_TOPIC_C37 = os.getenv("C37_TOPIC", KAFKA_TOPIC)
INFLUX_URL = os.getenv("INFLUX_URL")
INFLUX_TOKEN = os.getenv("INFLUX_TOKEN")
INFLUX_ORG = os.getenv("INFLUX_ORG")
INFLUX_BUCKET = os.getenv("INFLUX_BUCKET")

MAX_KAFKA_BYTES = 16_000_000
CHECKPOINT_PREFIX = "iec.harmonics.v1:"


class InvalidSample(ValueError):
    """A permanent input error that can be recorded and acknowledged."""


def init_logger(app_name):
    logger = logging.getLogger(app_name)
    logger.propagate = False
    if not logger.handlers:
        loki_url = os.getenv("loki_address")
        light_logs = os.getenv("IEC_LIGHT_LOGS", "1") == "1"
        if not light_logs and loki_url:
            import logging_loki

            logger.addHandler(logging_loki.LokiHandler(
                url=loki_url, tags={"app": app_name, "env": "dev"}, version="1",
                auth=(os.getenv("LOKI_USER"), os.getenv("LOKI_PASSWORD")),
            ))
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
        logger.addHandler(console)
        logger.setLevel(logging.INFO if light_logs else logging.DEBUG)
    return logger


def build_connection(group):
    config = {
        "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP"],
        "group.id": group,
        "enable.auto.commit": False,
        "enable.auto.offset.store": False,
        "auto.offset.reset": "earliest",
        "max.partition.fetch.bytes": MAX_KAFKA_BYTES,
        "fetch.max.bytes": 32_000_000,
        "receive.message.max.bytes": 32_000_512,
        "queued.max.messages.kbytes": 32_768,
        "socket.timeout.ms": 10_000,
        "max.poll.interval.ms": 300_000,
    }
    user, password = os.getenv("KAFKA_USER"), os.getenv("KAFKA_PASSWORD")
    if user and password:
        config.update({
            "security.protocol": os.getenv("KAFKA_SECURITY_PROTOCOL", "SASL_PLAINTEXT"),
            "sasl.mechanism": os.getenv("KAFKA_SASL_MECHANISM", "PLAIN"),
            "sasl.username": user, "sasl.password": password,
        })
    return config


def parse_timestamp(raw_ts: str) -> str:
    return rfc3339(timestamp_ns(raw_ts))


def sample_timestamp(sample) -> int:
    if "_iec_timestamp_ns" in sample:
        return sample["_iec_timestamp_ns"]
    try:
        return timestamp_ns(sample["timeStamp"])
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        raise InvalidSample("invalid_acquisition_timestamp") from exc


def phases(value):
    try:
        voltages = tuple(float(x) for x in value["voltages"])
        currents = tuple(float(x) for x in value["currents"])
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        raise InvalidSample("invalid_phase_values") from exc
    if len(voltages) != 3 or len(currents) != 3 or not all(map(math.isfinite, voltages + currents)):
        raise InvalidSample("invalid_phase_values")
    return voltages, currents


def _expand_samples(obj):
    if isinstance(obj, dict) and obj.get("schema") == "iec61850.samples.batch.v1":
        samples = obj.get("samples")
        if (not isinstance(samples, list) or not 1 <= len(samples) <= 4800
                or obj.get("sample_count", len(samples)) != len(samples)):
            raise InvalidSample("malformed_batch")
        return samples
    if isinstance(obj, dict):
        return [obj]
    raise InvalidSample("malformed_envelope")


def latency_for(sample, envelope_enqueue, receive_ns):
    """Return signed latency, the source clock, and signed acquisition age."""
    acquired_ns = sample_timestamp(sample)
    age = (receive_ns - acquired_ns) / 1e6
    if envelope_enqueue is not None:
        return (receive_ns - envelope_enqueue) / 1e6, "producer_kafka_enqueue", age
    sent = _producer_timestamp(sample.get("producerSentTime"))
    if sent is not None:
        return (receive_ns - sent) / 1e6, "producer_sample_preparation", age
    return age, "acquisition_timestamp", age


def _producer_timestamp(value):
    if value:
        try:
            return timestamp_ns(value, legacy_utc=True)
        except (TypeError, ValueError, OverflowError):
            pass
    return None


def _bounded_env(name, default, minimum, maximum):
    value = int(os.getenv(name, str(default)))
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


class InfluxBatchWriter:
    def __init__(self, writer, logger, *, chunk_size=2000, attempts=4, sleep=time.sleep):
        self.writer = writer
        self.logger = logger
        self.chunk_size = chunk_size
        self.attempts = attempts
        self.sleep = sleep

    def write(self, points):
        for i in range(0, len(points), self.chunk_size):
            chunk = points[i:i + self.chunk_size]
            for attempt in range(self.attempts):
                try:
                    self.writer.write(bucket=INFLUX_BUCKET, org=INFLUX_ORG, record=chunk)
                    break
                except (ApiException, HTTPError, OSError) as exc:
                    status = getattr(exc, "status", 0) or 0
                    retry = status in {0, 408, 425, 429} or status >= 500
                    if not retry or attempt + 1 == self.attempts:
                        raise RuntimeError(f"InfluxDB write failed (status {status}, {type(exc).__name__})") from None
                    self.logger.warning("InfluxDB write retry %d/%d (status %s)", attempt + 1, self.attempts - 1, status)
                    self.sleep(min(.25 * 2 ** attempt, 2.0))


@dataclass
class PartitionState:
    processor: object
    high_offset: int | None = None
    records: list = field(default_factory=list)
    processed: int = 0
    samples: int = 0
    rejected: int = 0
    messages: int = 0

    def reset_batch(self):
        self.records.clear()
        self.processed = self.samples = self.rejected = self.messages = 0


class BufferedDelivery:
    """Bounded synchronous batches with explicit Kafka offsets per partition."""

    def __init__(self, consumer, writer, process_fn, logger, topic, group, *, processor_factory=None):
        self.consumer = consumer
        self.writer = writer
        self.process_fn = process_fn
        self.factory = processor_factory
        self.logger = logger
        self.topic = topic
        self.group = group
        self.partitions = {}
        self.total_processed = 0
        self.total_messages = 0
        self.total_sample_points = 0
        self.total_rejected = 0
        self.total_points = 0
        self.last_write_ms = 0.0
        self.last_persisted_utc = None

    def assign(self, consumer, partitions):
        saved = consumer.committed(partitions, timeout=10.0) if self.factory else partitions
        for part in saved:
            checkpoint = {}
            if self.factory and part.error:
                raise KafkaException(part.error)
            if self.factory and part.metadata and part.metadata.startswith(CHECKPOINT_PREFIX):
                checkpoint = json.loads(part.metadata.removeprefix(CHECKPOINT_PREFIX))
            self.partitions[part.partition] = PartitionState(self.factory(checkpoint) if self.factory else self.process_fn)

    def revoke(self, _consumer, partitions):
        for part in partitions:
            self.partitions.pop(part.partition, None)

    @property
    def pending_samples(self):
        return sum(max(state.samples, state.messages) for state in self.partitions.values())

    def _record_rejects(self, state, message, errors, receive_ns):
        if not errors:
            return
        clock_ms = message.timestamp()[1]
        anchor = clock_ms * 1_000_000 if clock_ms >= 0 else receive_ns // 1_000_000 * 1_000_000
        point = (Point("ingestion_rejections").tag("topic", self.topic).tag("consumer", self.group)
                 .tag("partition", str(message.partition())).time(anchor + message.offset() % 1_000_000)
                 .field("offset", int(message.offset())).field("rejected", len(errors))
                 .field("details", json.dumps(errors, separators=(",", ":"))))
        state.records.append(point)
        state.rejected += len(errors)
        self.logger.warning("Rejected %d input record(s) topic=%s partition=%d offset=%d",
                            len(errors), self.topic, message.partition(), message.offset())

    def add(self, message, receive_ns):
        state = self.partitions[message.partition()]
        state.high_offset = message.offset() + 1
        state.messages += 1
        receive_utc = rfc3339(receive_ns)
        try:
            if len(message.value() or b"") > MAX_KAFKA_BYTES:
                raise InvalidSample("oversized_envelope")
            obj = json.loads(message.value())
            samples = _expand_samples(obj)
        except (InvalidSample, ValueError, TypeError, RecursionError) as exc:
            reason = str(exc) if isinstance(exc, InvalidSample) else "invalid_json"
            self._record_rejects(state, message, [[None, reason]], receive_ns)
            return

        errors = []
        first = last = None
        latency_samples = 0
        start = time.monotonic_ns()
        enqueue = _producer_timestamp(obj.get("producerKafkaEnqueueTime"))
        state.samples += len(samples)
        for index, sample in enumerate(samples):
            try:
                if not isinstance(sample, dict):
                    raise InvalidSample("sample_is_not_an_object")
                # Discard any producer-supplied private field before normalization.
                sample.pop("_iec_timestamp_ns", None)
                sample["_iec_timestamp_ns"] = sample_timestamp(sample)
                if not sample.get("MeasurePoint"):
                    raise InvalidSample("missing_measure_point")
                ms, origin, age = latency_for(sample, enqueue, receive_ns)
                if self.factory:
                    result = state.processor(sample, ms, message.offset())
                else:
                    result = state.processor(sample, ms)
            except InvalidSample as exc:
                errors.append([index, str(exc)])
                continue
            state.processed += 1
            if first is None:
                first = sample["_iec_timestamp_ns"]
            last = ms, origin, age
            latency_samples += 1
            if isinstance(result, list):
                state.records.extend(result)
            elif result is not None:
                state.records.append(result)
        self._record_rejects(state, message, errors, receive_ns)
        if last is not None:
            last_ms, origin, last_age = last
            point = (Point("latency").tag("topic", self.topic).tag("consumer", self.group)
                     .tag("partition", str(message.partition())).time(first)
                     .field("latency_ms", last_ms).field("acquisition_age_ms", last_age)
                     .field("latency_origin", origin).field("clock_sync_verified", False)
                     .field("consumer_received_utc", receive_utc).field("samples", latency_samples)
                     .field("processing_ms", (time.monotonic_ns() - start) / 1e6))
            state.records.append(point)

    def flush(self, now):
        offsets = []
        points = []
        flushed = []
        for partition, state in self.partitions.items():
            if self.factory:
                state.records.extend(state.processor.idle_points(now))
            if not state.records and not state.messages:
                continue
            if state.high_offset is None:
                raise RuntimeError("Pending writes without a Kafka offset")
            next_offset = state.high_offset
            metadata = ""
            if self.factory:
                next_offset = state.processor.next_offset(next_offset)
                metadata = CHECKPOINT_PREFIX + json.dumps(state.processor.starts, separators=(",", ":"))
            offsets.append(TopicPartition(self.topic, partition, next_offset, metadata))
            points.extend(state.records)
            flushed.append(state)
        if not offsets:
            return
        started = time.monotonic()
        self.writer.write(points)
        self.last_write_ms = (time.monotonic() - started) * 1000
        if points:
            self.last_persisted_utc = rfc3339(time.time_ns())
        committed = self.consumer.commit(offsets=offsets, asynchronous=False)
        for offset in committed:
            if offset.error:
                raise KafkaException(offset.error)
        self.total_points += len(points)
        for state in flushed:
            self.total_processed += state.processed
            self.total_messages += state.messages
            self.total_rejected += state.rejected
            if self.group in {"storage", "metrics"}:
                self.total_sample_points += state.processed
            state.reset_batch()


def _snapshot(app_name, delivery, last, now):
    elapsed = max(now - last["at"], 1e-9)
    metrics = {
        "schema": "iec.activity.v1", "role": "consumer",
        "component": {"storage": "consumer-storage", "metrics": "consumer-clarke",
                      "harmonics": "consumer-harmonics", "ai_group": "consumer-ai"}.get(delivery.group, app_name),
        "consumer_group": delivery.group, "active": True,
        "samples_per_s": round((delivery.total_processed - last["samples"]) / elapsed, 2),
        "kafka_messages_per_s": round((delivery.total_messages - last["messages"]) / elapsed, 2),
        "samples_persisted_per_s": round((delivery.total_sample_points - last["persisted"]) / elapsed, 2),
        "samples_processed": delivery.total_processed, "samples_persisted": delivery.total_sample_points,
        "influx_points_persisted": delivery.total_points, "influx_write_ms": delivery.last_write_ms,
        "errors": delivery.total_rejected, "last_persisted_utc": delivery.last_persisted_utc,
        "late_samples": sum(getattr(state.processor, "late_samples", 0) for state in delivery.partitions.values()),
        "time_utc": datetime.now(timezone.utc).isoformat(),
    }
    if delivery.group not in {"storage", "metrics"}:
        metrics.pop("samples_persisted", None)
        metrics.pop("samples_persisted_per_s", None)
    last.update(at=now, samples=delivery.total_processed, messages=delivery.total_messages,
                persisted=delivery.total_sample_points)
    _write_json(os.getenv("IEC_METRICS_FILE"), metrics)
    return metrics


def _write_json(path, data):
    if path:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        temp = dest.with_suffix(".tmp")
        temp.write_text(json.dumps(data), encoding="utf8")
        temp.replace(dest)


def _consume(consumer, delivery, stop, heartbeat, *, batch_samples, batch_seconds):
    consumer.subscribe([delivery.topic], on_assign=delivery.assign, on_revoke=delivery.revoke, on_lost=delivery.revoke)
    last_flush = time.monotonic()
    while not stop.is_set():
        message = consumer.poll(min(batch_seconds, .05))
        if message is not None:
            error = message.error()
            if error is None:
                delivery.add(message, time.time_ns())
            elif error.fatal():
                raise KafkaException(error)
            elif error.code() != KafkaError._PARTITION_EOF:
                delivery.logger.warning("Kafka polling error: %s", error.name())
        now = time.monotonic()
        if delivery.pending_samples >= batch_samples or now - last_flush >= batch_seconds:
            delivery.flush(now)
            last_flush = now
        heartbeat(now)
    delivery.flush(time.monotonic())


def run_consumer(app_name, consumer_group, process_fn=None, topic=None, *, processor_factory=None):
    logger = init_logger(app_name)
    target = topic or KAFKA_TOPIC
    if not target or not all((INFLUX_URL, INFLUX_TOKEN, INFLUX_ORG, INFLUX_BUCKET)):
        raise ValueError("Kafka topic or InfluxDB configuration is missing")
    batch_samples = _bounded_env("IEC_WRITE_BATCH_SAMPLES", 1000, 1, 4800)
    batch_seconds = _bounded_env("IEC_WRITE_BATCH_MS", 200, 10, 2000) / 1000
    chunk_size = _bounded_env("IEC_WRITE_CHUNK_POINTS", 2000, 500, 5000)
    attempts = _bounded_env("IEC_WRITE_ATTEMPTS", 4, 1, 5)
    timeout = _bounded_env("IEC_WRITE_TIMEOUT_MS", 5000, 500, 5000)
    config = build_connection(consumer_group)
    stop = Event()
    handlers = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGINT, signal.SIGTERM)}
    consumer = None
    try:
        consumer = Consumer(config)
        with InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG,
                            enable_gzip=True, timeout=timeout, retries=None) as client:
            with client.write_api(write_options=SYNCHRONOUS) as api:
                writer = InfluxBatchWriter(api, logger, chunk_size=chunk_size, attempts=attempts)
                delivery = BufferedDelivery(consumer, writer, process_fn, logger, target, consumer_group,
                                            processor_factory=processor_factory)
                last = {"at": time.monotonic(), "samples": 0, "messages": 0, "persisted": 0}

                def heartbeat(now):
                    if now - last["at"] < 1.0:
                        return
                    try:
                        stats = _snapshot(app_name, delivery, last, now)
                        api.write(bucket=INFLUX_BUCKET, org=INFLUX_ORG,
                                  record=Point("throughput").tag("topic", target).tag("consumer", consumer_group)
                                  .field("messages_per_sec", stats["kafka_messages_per_s"])
                                  .field("samples_per_sec", stats["samples_per_s"])
                                  .field("samples_persisted_per_sec", stats.get("samples_persisted_per_s"))
                                  .time(time.time_ns()))
                        if consumer.assignment():
                            _write_json(os.getenv("IEC_READY_FILE"), {"time_utc": datetime.now(timezone.utc).isoformat()})
                    except (ApiException, HTTPError, OSError) as exc:
                        logger.warning("Throughput metric unavailable (%s)", type(exc).__name__)

                logger.info("Subscribed topic=%s group=%s", target, consumer_group)
                _consume(consumer, delivery, stop, heartbeat, batch_samples=batch_samples, batch_seconds=batch_seconds)
    finally:
        if consumer is not None:
            consumer.close()
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
