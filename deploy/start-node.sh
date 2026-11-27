#!/usr/bin/env bash
set -euo pipefail
ROLE="${1:?Usage: start-node.sh kafka|influx|loki|storage|clarke|harmonics|ai|interface}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; cd "$ROOT"
case "$ROLE" in kafka|influx|loki|storage|clarke|harmonics|ai|interface) ;; *) echo "Unknown role" >&2; exit 2;; esac
# Only EC2 nodes call this. The producer is NEVER containerized or placed in cloud.
# Normalize Windows line endings.
for p in config/*.env deploy/runtime.env; do
    if [ -f "$p" ]; then
        sed -i 's/\r$//' "$p"
    fi
done
if [ -f deploy/runtime.env ]; then set -a; source deploy/runtime.env; set +a; fi
# Refresh dynamically assigned IPv4 on every boot. This is NOT an Elastic IP.
METADATA_TOKEN=$(curl -fsS -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' http://169.254.169.254/latest/api/token)
export PRIVATE_IP=$(curl -fsS -H "X-aws-ec2-metadata-token: $METADATA_TOKEN" http://169.254.169.254/latest/meta-data/local-ipv4)
export PUBLIC_IP=$(curl -fsS -H "X-aws-ec2-metadata-token: $METADATA_TOKEN" http://169.254.169.254/latest/meta-data/public-ipv4)
export DEFAULT_TOPIC="${DEFAULT_TOPIC:-CWSproyect}"
export KAFKA_HOST="${KAFKA_HOST:-127.0.0.1}" INFLUX_HOST="${INFLUX_HOST:-127.0.0.1}" LOKI_HOST="${LOKI_HOST:-127.0.0.1}"
for p in config/influx.env config/consumers.env config/interface.env; do test -s "$p" || { echo "Missing config: $p"; exit 3; }; done
chmod 600 config/*.env
mkdir -p monitor/state
chmod 700 monitor/state
if [ "$ROLE" = loki ]; then
  # Existing nginx config requires Basic auth; derive htpasswd on the Loki EC2 only.
  set -a; source config/consumers.env; set +a
  test -n "$LOKI_USER" && test -n "$LOKI_PASSWORD"
  HASH=$(printf '%s' "$LOKI_PASSWORD" | openssl passwd -apr1 -stdin)
  printf '%s:%s\n' "$LOKI_USER" "$HASH" > loki/.htpasswd
  chmod 644 loki/.htpasswd
fi
if [[ "$ROLE" == storage || "$ROLE" == clarke || "$ROLE" == harmonics || "$ROLE" == ai ]]; then
  for service in "$KAFKA_HOST:9092" "$INFLUX_HOST:8086" "$LOKI_HOST:3101"; do
    addr="${service%:*}"; port="${service#*:}"
    echo "Waiting for $service"
    for i in {1..120}; do (echo >/dev/tcp/"$addr"/"$port") >/dev/null 2>&1 && break; sleep 5; done
    (echo >/dev/tcp/"$addr"/"$port") >/dev/null 2>&1 || { echo "Timeout $service"; exit 4; }
  done
fi
if [ "$ROLE" = interface ]; then
  for i in {1..120}; do (echo >/dev/tcp/"$INFLUX_HOST"/8086) >/dev/null 2>&1 && break; sleep 5; done
fi
# --force-recreate ensures dynamically allocated public IP changes are re-advertised.
docker compose -f deploy/compose.aws.yml --profile "$ROLE" up -d --build --force-recreate
echo "[service=$ROLE] docker compose up finished"
