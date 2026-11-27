#!/bin/bash
set -e

echo "⏳ Waiting for Zookeeper (zookeeper:2181)..."
while ! nc -z zookeeper 2181; do
  sleep 1
done
echo "✅ Zookeeper is up!"

# Obtener IP privada local (de la interfaz principal)
PRIVATE_IP=$(hostname -I | awk '{print $1}')
# Obtener IP pública externa (solo si hay internet)
PUBLIC_IP=$(curl -s https://api.ipify.org || echo "$PRIVATE_IP")

echo "🌐 Private IP: $PRIVATE_IP"
echo "🌍 Public IP:  $PUBLIC_IP"

# Configurar los listeners (sin usar nombres DNS)
export KAFKA_ADVERTISED_LISTENERS="INTERNAL://${PRIVATE_IP}:9092,EXTERNAL://${PUBLIC_IP}:9093"
echo "🔧 Using KAFKA_ADVERTISED_LISTENERS=${KAFKA_ADVERTISED_LISTENERS}"

# Iniciar Kafka
exec /usr/bin/start-kafka.sh
