import os
import time
import json
import logging
import traceback
from pathlib import Path
import logging_loki
import numpy as np
from datetime import datetime , timezone
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
from influxdb_client import InfluxDBClient, WriteOptions, Point
from quixstreams import Application
from quixstreams.kafka.configuration import ConnectionConfig

# Cargar archivo .env (puedes parametrizar el nombre si quieres)
load_dotenv("configpy.env")

# ====================
# Configuración Global
# ====================
KAFKA_BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP")
KAFKA_SECURITY_PROTOCOL = os.getenv("KAFKA_SECURITY_PROTOCOL", "sasl_plaintext")
KAFKA_SASL_MECHANISM = os.getenv("KAFKA_SASL_MECHANISM", "PLAIN")
KAFKA_USER = os.getenv("KAFKA_USER")
KAFKA_PASSWORD = os.getenv("KAFKA_PASSWORD")

INFLUX_URL = os.getenv("INFLUX_URL")
INFLUX_TOKEN = os.getenv("INFLUX_TOKEN")
INFLUX_ORG = os.getenv("INFLUX_ORG")
INFLUX_BUCKET = os.getenv("INFLUX_BUCKET")

KAFKA_TOPIC = os.getenv("default_topic")
# Dedicated topic for C37.118 stream (fallback to default)
KAFKA_TOPIC_C37 = os.getenv("C37_TOPIC", KAFKA_TOPIC)

LOKI_URL = os.getenv("loki_address")
LOKI_AUTH = (os.getenv("LOKI_USER"), os.getenv("LOKI_PASSWORD"))

# ====================
# Utilidades
# ====================
def init_logger(app_name="consumer"):
    """Use lightweight stdout + external observer rather than per-sample Loki HTTP."""
    logger = logging.getLogger(app_name)
    logger.propagate = False
    if not logger.handlers:
        if os.getenv('IEC_LIGHT_LOGS', '1') != '1' and LOKI_URL:
            logger.addHandler(logging_loki.LokiHandler(
                url=LOKI_URL, tags={"app": app_name, "env": "dev"}, version="1", auth=LOKI_AUTH
            ))
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter('%(asctime)s %(name)s %(levelname)s %(message)s'))
        logger.addHandler(console)
    logger.setLevel(logging.WARNING if os.getenv('IEC_LIGHT_LOGS', '1') == '1' else logging.DEBUG)
    return logger


def _expand_samples(obj):
    if isinstance(obj, dict) and obj.get('schema') == 'iec61850.samples.batch.v1':
        samples = obj.get('samples')
        if not isinstance(samples, list) or not 1 <= len(samples) <= 4800:
            raise ValueError('Malformed sample batch')
        if not all(isinstance(x, dict) for x in samples):
            raise ValueError('Batch contains invalid record')
        return samples
    if isinstance(obj, dict):
        return [obj]
    raise ValueError('Kafka message must be JSON object')


def _time_sent(sample):
    if sample.get('producerSentTime'):
        return datetime.strptime(sample['producerSentTime'], '%Y/%m/%d %H:%M:%S.%f').replace(tzinfo=timezone.utc)
    raw = sample['timeStamp']
    if 'T' in raw and raw.endswith('Z'):
        return datetime.fromisoformat(raw.replace('Z', '+00:00'))
    return datetime.fromisoformat(parse_timestamp(raw).replace('Z', '+00:00'))


def _snapshot(app_name, group, total_samples, total_messages, errors, last, now):
    path = os.getenv('IEC_METRICS_FILE')
    if not path:
        return
    elapsed = max(now-last['at'], 1e-9)
    data = {
        'schema': 'iec.activity.v1', 'role': 'consumer',
        'component': {'storage':'consumer-storage','metrics':'consumer-clarke',
                      'harmonics':'consumer-harmonics','ai_group':'consumer-ai'}.get(group, app_name),
        'consumer_group': group, 'active': True,
        'samples_per_s': round((total_samples-last['samples'])/elapsed, 2),
        'kafka_messages_per_s': round((total_messages-last['messages'])/elapsed, 2),
        'errors': errors, 'time_utc': datetime.now(timezone.utc).isoformat(),
    }
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_suffix('.tmp')
    temp.write_text(json.dumps(data), encoding='utf8')
    temp.replace(dest)
    last.update({'at': now, 'samples': total_samples, 'messages': total_messages})


def build_connection():
    if KAFKA_USER and KAFKA_PASSWORD:
        return ConnectionConfig(
            bootstrap_servers=KAFKA_BOOTSTRAP,
            security_protocol=KAFKA_SECURITY_PROTOCOL,
            sasl_mechanism=KAFKA_SASL_MECHANISM,
            sasl_username=KAFKA_USER,
            sasl_password=KAFKA_PASSWORD
        )
    else:
        return KAFKA_BOOTSTRAP

def init_influx():
    client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
    write_api = client.write_api(write_options=WriteOptions(batch_size=500, flush_interval=1000))
    return write_api

def parse_timestamp(raw_ts: str) -> str:
    main, frac = raw_ts.split(".")
    frac = frac.ljust(9, "0")[:9]
    dt = datetime.strptime(f"{main}.{frac[:6]}", "%Y/%m/%d %H:%M:%S.%f")
    dt_col = dt.replace(tzinfo=ZoneInfo("America/Bogota"))
    dt_utc = dt_col.astimezone(ZoneInfo("UTC"))
    return dt_utc.strftime("%Y-%m-%dT%H:%M:%S") + f".{frac}Z"

def run_consumer(app_name, consumer_group, process_fn, topic: str | None = None):
    """Original consumer contract plus transparent batch expansion and low-rate stats.

    Existing process_storage/process_metrics/process_harmonics/process_ai are unmodified.
    Work is still performed for EACH electrical sample, regardless of Kafka batch size.
    """
    logger = init_logger(app_name)
    conn = build_connection()
    writer = init_influx()
    app = Application(broker_address=conn,
                      loglevel='WARNING' if os.getenv('IEC_LIGHT_LOGS','1') == '1' else 'DEBUG',
                      consumer_group=consumer_group, auto_offset_reset='latest')
    target_topic = topic or KAFKA_TOPIC
    total_samples = 0
    total_messages = 0
    processing_errors = 0
    last = {'at': time.monotonic(), 'samples': 0, 'messages': 0}
    print(f'[IEC_CONSUMER] {app_name} subscribed topic={target_topic} group={consumer_group}', flush=True)
    try:
        with app.get_consumer() as consumer:
            consumer.subscribe([target_topic])
            while True:
                msg = consumer.poll(0.25)
                if msg is not None:
                    if msg.error() is not None:
                        processing_errors += 1
                        logger.error('Kafka error: %s', msg.error())
                    else:
                        try:
                            records = _expand_samples(json.loads(msg.value()))
                            total_messages += 1
                            points = []
                            valid = 0
                            for sample in records:
                                try:
                                    latency_ms = abs((datetime.now(timezone.utc) - _time_sent(sample)).total_seconds()*1000.0)
                                    result = process_fn(sample, latency_ms)
                                    if isinstance(result, list):
                                        points.extend(result)
                                    elif result is not None:
                                        points.append(result)
                                    valid += 1
                                except Exception as exc:
                                    processing_errors += 1
                                    if processing_errors <= 5:
                                        logger.error('Sample processing failed: %s', exc)
                            total_samples += valid
                            if points:
                                writer.write(bucket=INFLUX_BUCKET, org=INFLUX_ORG, record=points)
                            # One latency point per Kafka envelope, not per electrical sample.
                            if valid:
                                writer.write(bucket=INFLUX_BUCKET, org=INFLUX_ORG,
                                             record=Point('latency').tag('topic',target_topic).tag('consumer',consumer_group)
                                             .field('latency_ms', float(latency_ms)).time(datetime.now(timezone.utc)))
                            consumer.store_offsets(msg)
                        except Exception as exc:
                            processing_errors += 1
                            logger.error('Kafka envelope processing failed: %s', exc)
                now = time.monotonic()
                if now - last['at'] >= 1.0:
                    elapsed = max(now-last['at'],1e-9)
                    per_sec = (total_samples-last['samples'])/elapsed
                    messages_sec = (total_messages-last['messages'])/elapsed
                    try:
                        _snapshot(app_name, consumer_group, total_samples, total_messages,
                                  processing_errors, last, now)
                    except Exception as exc:
                        if processing_errors <= 5: logger.warning('Observer snapshot error: %s', exc)
                        last.update({'at': now, 'samples': total_samples, 'messages': total_messages})
                    try:
                        writer.write(bucket=INFLUX_BUCKET, org=INFLUX_ORG,
                                     record=Point('throughput').tag('topic', target_topic).tag('consumer', consumer_group)
                                     .field('messages_per_sec', float(messages_sec))
                                     .field('samples_per_sec', float(per_sec)).time(datetime.now(timezone.utc)))
                    except Exception as exc:
                        if processing_errors <= 5: logger.warning('Throughput Influx error: %s', exc)
    except KeyboardInterrupt:
        print(f'[IEC_CONSUMER] stopping {app_name}', flush=True)
    finally:
        try:
            # Observer declares inactive when snapshot timestamp becomes stale.
            if hasattr(writer, 'flush'):
                writer.flush()
        except Exception:
            pass
