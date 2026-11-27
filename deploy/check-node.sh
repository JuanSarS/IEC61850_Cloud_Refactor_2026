#!/usr/bin/env bash
set -euo pipefail
ROLE="${1:?role missing}"
cd /opt/iec61850/IEC61850_Cloud_Refactor_2026
systemctl is-active --quiet iec61850-node.service || { echo "[FAIL] node service inactive: $ROLE"; exit 2; }
case "$ROLE" in
 kafka)
   for name in zookeeper kafka observer-hub; do
     docker inspect --format '{{.State.Running}}' "iec61850-${name}-1" | grep -q true || exit 3
   done
   docker exec iec61850-kafka-1 kafka-topics.sh --bootstrap-server localhost:9092 --list
   ;;
 influx)
   docker inspect --format '{{.State.Running}}' iec61850-influxdb-1 | grep -q true || exit 3
   curl -fsS --max-time 8 http://127.0.0.1:8086/health
   ;;
 loki)
   docker inspect --format '{{.State.Running}}' iec61850-loki-1 | grep -q true || exit 3
   docker inspect --format '{{.State.Running}}' iec61850-loki-proxy-1 | grep -q true || exit 3
   docker exec iec61850-loki-1 wget -qO- http://localhost:3100/ready
   ;;
 storage|clarke|harmonics|ai)
   docker inspect --format '{{.State.Running}}' "iec61850-consumer-${ROLE}-1" | grep -q true || exit 3
   docker inspect --format '{{.State.Running}}' "iec61850-observer-${ROLE}-1" | grep -q true || exit 4
   ;;
 interface)
   docker inspect --format '{{.State.Running}}' iec61850-interface-back-1 | grep -q true || exit 3
   docker inspect --format '{{.State.Running}}' iec61850-interface-front-1 | grep -q true || exit 3
   curl -fsS --max-time 10 http://127.0.0.1:8080/api/v1/meta/schema >/dev/null
   ;;
 *) echo "Unknown role $ROLE" >&2;exit 2;;
esac
echo "[PASS] role=$ROLE healthy"
