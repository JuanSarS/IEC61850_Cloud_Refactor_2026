import json
import sys
import os
import time
import random
from datetime import datetime
from quixstreams import Application
from quixstreams.kafka.configuration import ConnectionConfig
from dotenv import load_dotenv

load_dotenv("configpy.env")

# ==================== CONFIG ====================
KAFKA_BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP")
KAFKA_SECURITY_PROTOCOL = os.getenv("KAFKA_SECURITY_PROTOCOL", "sasl_plaintext")
KAFKA_SASL_MECHANISM = os.getenv("KAFKA_SASL_MECHANISM", "PLAIN")
KAFKA_USER = os.getenv("KAFKA_USER")
KAFKA_PASSWORD = os.getenv("KAFKA_PASSWORD")
KAFKA_TOPIC = os.getenv("default_topic")

SEND_INTERVAL = float(os.getenv("SEND_INTERVAL", 0.5))  # segundos entre mensajes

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


def main():
    if len(sys.argv) < 4:
        print("Uso: python producer_stress.py <message_id> <base_value> <flow_type>")
        sys.exit(1)

    device_id = sys.argv[1]
    base_value = float(sys.argv[2])
    flow_type = sys.argv[3]  # e.g., "PMU", "SV", etc.

    connection = create_connection()
    app = Application(broker_address=connection, loglevel="INFO")

    with app.get_producer() as producer:
        print(f"[{flow_type}] Fuente {device_id} iniciada...")
        while True:
            msg_time = int(time.time() * 1000)
            message = {
                "device_id": device_id,
                "flow_type": flow_type,
                "producerSentTime": msg_time,
                "measurements": {
                    "voltage": base_value + random.uniform(-1, 1),
                    "current": base_value + random.uniform(-0.5, 0.5)
                }
            }

            producer.produce(
                topic=KAFKA_TOPIC,
                key=device_id,
                value=json.dumps(message)
            )
            print(f"Enviado: {message}")
            time.sleep(SEND_INTERVAL)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Productor detenido.")
