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

# ==================== FUNCIONES ====================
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


def process_message(msg_value):
    """Calcula la latencia y la guarda en Influx"""
    try:
        data = json.loads(msg_value)
        producer_time = int(data["producerSentTime"])
        consumer_time = int(time.time() * 1000)
        latency_ms = consumer_time - producer_time

        print(f"Mensaje {data['message_id']} - Latencia: {latency_ms} ms")

        # Guarda en Influx
        with InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG) as client:
            write_api = client.write_api(write_options=None)
            point = (
                Point("latency_measure")
                .field("latency_ms", latency_ms)
                .field("producer_time", producer_time)
                .field("consumer_time", consumer_time)
                .field("message_id", data["message_id"])
                .time(datetime.utcnow(), WritePrecision.MS)
            )
            write_api.write(bucket=INFLUX_BUCKET, record=point)
    except Exception as e:
        print("Error procesando mensaje:", e)


def main():
    connection = create_connection()
    app = Application(broker_address=connection, consumer_group="latency-test", loglevel="INFO")

    topic = app.topic(KAFKA_TOPIC)
    with app.get_consumer() as consumer:
        consumer.subscribe(topic.name)
        for msg in consumer:
            process_message(msg.value())
            consumer.commit()


if __name__ == "__main__":
    main()
