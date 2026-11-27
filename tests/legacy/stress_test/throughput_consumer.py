import json
import time
import os
from datetime import datetime
from quixstreams import Application
from quixstreams.kafka.configuration import ConnectionConfig
from influxdb_client import InfluxDBClient, Point, WritePrecision
from dotenv import load_dotenv

load_dotenv("configpy.env")

# ==================== CONFIG ====================
KAFKA_BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP")
KAFKA_SECURITY_PROTOCOL = os.getenv("KAFKA_SECURITY_PROTOCOL", "sasl_plaintext")
KAFKA_SASL_MECHANISM = os.getenv("KAFKA_SASL_MECHANISM", "PLAIN")
KAFKA_USER = os.getenv("KAFKA_USER")
KAFKA_PASSWORD = os.getenv("KAFKA_PASSWORD")
KAFKA_TOPIC = os.getenv("default_topic")

INFLUX_URL = os.getenv("INFLUX_URL")
INFLUX_TOKEN = os.getenv("INFLUX_TOKEN")
INFLUX_ORG = os.getenv("INFLUX_ORG")
INFLUX_BUCKET = os.getenv("INFLUX_BUCKET")

def create_connection():
    if KAFKA_USER and KAFKA_PASSWORD:
        return ConnectionConfig(
            bootstrap_servers=KAFKA_BOOTSTRAP,
            security_protocol=KAFKA_SECURITY_PROTOCOL,
            sasl_mechanism=KAFKA_SASL_MECHANISM,
            sasl_username=KAFKA_USER,
            sasl_password=KAFKA_PASSWORD
        )
    return KAFKA_BOOTSTRAP


def main():
    connection = create_connection()
    app = Application(broker_address=connection, consumer_group="throughput-test", loglevel="INFO")
    topic = app.topic(KAFKA_TOPIC)

    msg_count = 0
    start_time = time.time()

    with app.get_consumer() as consumer, InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG) as influx:
        write_api = influx.write_api(write_options=None)
        consumer.subscribe(topic.name)
        print("Esperando mensajes...")

        while True:
            for msg in consumer:
                msg_count += 1
                now_ms = int(time.time() * 1000)

                try:
                    data = json.loads(msg.value())
                    latency = now_ms - int(data["producerSentTime"])
                    device_id = data.get("device_id", "unknown")
                    flow_type = data.get("flow_type", "unknown")

                    point = (
                        Point("throughput_test")
                        .field("latency_ms", latency)
                        .field("count", msg_count)
                        .field("flow_type", flow_type)
                        .tag("device_id", device_id)
                        .time(datetime.utcnow(), WritePrecision.MS)
                    )
                    write_api.write(bucket=INFLUX_BUCKET, record=point)
                except Exception as e:
                    print("Error procesando mensaje:", e)

                # Mide throughput cada 10s
                if msg_count % 100 == 0:
                    elapsed = time.time() - start_time
                    print(f"Throughput: {msg_count / elapsed:.2f} msg/s")


if __name__ == "__main__":
    main()
