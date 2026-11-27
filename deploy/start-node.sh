#!/usr/bin/env bash
set -euo pipefail
role="${1:?Usage: start-node.sh kafka|influx|loki|storage|clarke|harmonics|ai|interface}"
mode="${2:-}"
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
case "$role" in kafka|influx|loki|storage|clarke|harmonics|ai|interface) ;; *) echo "Unknown role" >&2; exit 2;; esac
case "$mode" in ""|--stop) ;; *) echo "Unknown startup mode" >&2; exit 2;; esac

for path in config/*.env deploy/runtime.env; do
    if [ -f "$path" ]; then sed -i 's/\r$//' "$path"; fi
done
if [ -f deploy/runtime.env ]; then set -a; source deploy/runtime.env; set +a; fi
export KAFKA_HOST="${KAFKA_HOST:-127.0.0.1}" INFLUX_HOST="${INFLUX_HOST:-127.0.0.1}" LOKI_HOST="${LOKI_HOST:-127.0.0.1}"
if [[ -z "${DEFAULT_TOPIC:-}" && -f config/consumers.env ]]; then
    DEFAULT_TOPIC=$(sed -n 's/^default_topic=//p' config/consumers.env | tail -n 1)
fi
export DEFAULT_TOPIC="${DEFAULT_TOPIC:-CWSproyect}"
if [[ ! "$DEFAULT_TOPIC" =~ ^[a-zA-Z0-9._-]{1,249}$ || "$DEFAULT_TOPIC" == . || "$DEFAULT_TOPIC" == .. ]]; then
    echo "Invalid Kafka data topic in configuration" >&2
    exit 3
fi
if [[ "$mode" == --stop ]]; then
    # Compose still interpolates listener variables while stopping established containers.
    export PRIVATE_IP=127.0.0.1 PUBLIC_IP=127.0.0.1
    exec docker compose -f deploy/compose.aws.yml --profile "$role" stop
fi

metadata=http://169.254.169.254/latest
token=$(curl -fsS --connect-timeout 2 --max-time 8 --retry 2 -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' "$metadata/api/token")
private_ip=$(curl -fsS --connect-timeout 2 --max-time 8 -H "X-aws-ec2-metadata-token: $token" "$metadata/meta-data/local-ipv4")
public_ip=$(curl -fsS --connect-timeout 2 --max-time 8 -H "X-aws-ec2-metadata-token: $token" "$metadata/meta-data/public-ipv4")
export PRIVATE_IP="$private_ip" PUBLIC_IP="$public_ip"

for path in config/influx.env config/consumers.env config/interface.env; do
    test -s "$path" || { echo "Missing config: $path" >&2; exit 3; }
done
chmod 600 config/*.env
mkdir -p monitor/state
chmod 700 monitor/state

if [[ "$role" == interface ]]; then
    # Only these DSP settings are passed to the Flask container.
    for key in HARM_FS HARM_DSP_MAX_ORDER HARM_DSP_WINDOW_CYCLES HARM_DSP_OVERLAP HARM_MIN_COVERAGE HARM_MAX_GAP_INTERVALS HARM_WINDOW HARM_AUTO_FS; do
        value=$(sed -n "s/^$key=//p" config/consumers.env | tail -n 1)
        if [[ -n "$value" ]]; then export "$key=$value"; fi
    done
fi

if [[ "$role" == kafka ]]; then
    retention_gib="${KAFKA_RETENTION_GIB:-24}"
    disk_gib="${KAFKA_DISK_GIB:-80}"
    if [[ ! "$retention_gib" =~ ^[1-9][0-9]*$ || ! "$disk_gib" =~ ^[1-9][0-9]*$ ]] || (( retention_gib >= disk_gib )); then
        echo "Kafka retention GiB must be a positive integer below disk capacity" >&2
        exit 3
    fi
    export KAFKA_RETENTION_BYTES=$((retention_gib * 1024 * 1024 * 1024))
fi
if [[ "$role" == loki ]]; then
    source config/consumers.env
    test -n "$LOKI_USER" && test -n "$LOKI_PASSWORD"
    hash=$(printf '%s' "$LOKI_PASSWORD" | openssl passwd -apr1 -stdin)
    printf '%s:%s\n' "$LOKI_USER" "$hash" > loki/.htpasswd
    chmod 644 loki/.htpasswd
fi
if [[ "$role" =~ ^(storage|clarke|harmonics|ai)$ ]]; then
    rm -f monitor/state/ready.json
fi

compose=(docker compose -f deploy/compose.aws.yml --profile "$role")
diagnose() {
    echo "[STARTUP] role=$role failed; container state:" >&2
    for id in $(timeout 10s "${compose[@]}" ps -a -q 2>/dev/null); do
        timeout 4s docker inspect --format '{{.Name}} status={{.State.Status}} exit={{.State.ExitCode}} OOM={{.State.OOMKilled}} restarts={{.RestartCount}}' "$id" >&2 || true
    done
}
if ! timeout 22m "${compose[@]}" up -d --build --force-recreate; then
    diagnose
    exit 4
fi

deadline=$((SECONDS + 180))
while (( SECONDS < deadline )); do
    if timeout 25s bash deploy/check-node.sh "$role" --startup; then
        exit 0
    fi
    sleep 5
done
echo "[STARTUP] readiness deadline exceeded for $role" >&2
diagnose
exit 5
