
import datetime
import sys
import json
import time
import os
from quixstreams import Application
from quixstreams.kafka.configuration import ConnectionConfig
from dotenv import load_dotenv
# -------------------------------------------------------
# CONFIGURACIÓN BÁSICA (ajusta a tu entorno)
# -------------------------------------------------------
load_dotenv("configpy.env")

# ====================
# Configuración Global
# ====================
KAFKA_BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP")
KAFKA_SECURITY_PROTOCOL = os.getenv("KAFKA_SECURITY_PROTOCOL", "sasl_plaintext")
KAFKA_SASL_MECHANISM = os.getenv("KAFKA_SASL_MECHANISM", "PLAIN")
KAFKA_USER = os.getenv("KAFKA_USER")
KAFKA_PASSWORD = os.getenv("KAFKA_PASSWORD")
KAFKA_TOPIC = os.getenv("default_topic")

# -------------------------------------------------------
# FUNCIONES
# -------------------------------------------------------
def create_producer():
    """Crea el productor Kafka."""
    if KAFKA_USER and KAFKA_PASSWORD:
        return ConnectionConfig(
            bootstrap_servers=KAFKA_BOOTSTRAP,
            security_protocol=KAFKA_SECURITY_PROTOCOL or "sasl_plaintext",
            sasl_mechanism=KAFKA_SASL_MECHANISM,
            sasl_username=KAFKA_USER,
            sasl_password=KAFKA_PASSWORD
        )
    else:
        return KAFKA_BOOTSTRAP


def main():
    # -------------------------------------------------------
    # 1. Leer parámetros desde JMeter (message_id, t_send_ms, value)
    # -------------------------------------------------------
    if len(sys.argv) < 4:
        print("Uso: python send_one_message.py <message_id> <t_send_ms> <value>")
        sys.exit(1)

    message_id = sys.argv[1]
    t_send_ms = int(sys.argv[2])
    value = float(sys.argv[3])
    ts = datetime.now()
    formatted_time = ts.strftime("%Y/%m/%d %H:%M:%S.%f") + "000"
    # -------------------------------------------------------
    # 2. Crear mensaje JSON
    # -------------------------------------------------------
    message = {
        "timeStamp": formatted_time,
            "currents": [
                1,
                -1,
                0
            ],
        "voltages":[0,0,0],
        "MeasurePoint": "jmeter_injection",
        "producerSentTime": t_send_ms,
        "message_id": message_id,
   }

    # -------------------------------------------------------
    # 3. Enviar a Kafka
    # -------------------------------------------------------
    conection = create_producer()
    app = Application(broker_address=conection, loglevel="DEBUG")
    with app.get_producer() as producer:
         producer.produce(
                topic=KAFKA_TOPIC,
                key="test_key",
                value=json.dumps(message)
            )
    # -------------------------------------------------------
    # 4. Confirmar salida (para que JMeter capture como éxito)
    # -------------------------------------------------------
    print(f"Mensaje {message_id} publicado con valor {value} en t_send_ms={t_send_ms}")
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"Error: {e}")
        sys.exit(1)