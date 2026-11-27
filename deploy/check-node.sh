#!/usr/bin/env bash
set -euo pipefail
role="${1:?role required}"
mode="${2:-}"
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
case "$role" in kafka|influx|loki|storage|clarke|harmonics|ai|interface) ;; *) echo "Unknown role: $role" >&2; exit 2;; esac
case "$mode" in ""|--startup) ;; *) echo "Unknown readiness mode: $mode" >&2; exit 2;; esac

running() {
    local service name status
    for service in "$@"; do
        name="iec61850-${service}-1"
        status=$(timeout 5s docker inspect --format '{{.State.Running}}' "$name" 2>/dev/null) || status=false
        [[ "$status" == true ]] || { echo "[READINESS] $name is not running" >&2; return 1; }
    done
}

probe() {
    case "$role" in
      kafka)
        running zookeeper kafka observer-hub || return
        timeout 12s docker exec iec61850-kafka-1 kafka-topics.sh --bootstrap-server localhost:9092 --list >/dev/null
        ;;
      influx)
        running influxdb || return
        curl -fsS --max-time 5 http://127.0.0.1:8086/health >/dev/null &&
            curl -fsS --max-time 5 http://127.0.0.1:8086/api/v2/setup |
            python3 -c 'import json,sys; sys.exit(json.load(sys.stdin).get("allowed") is not False)'
        ;;
      loki)
        running loki loki-proxy || return
        # Check the authenticated route used by the observers without putting the password in argv.
        (
            source config/consumers.env
            test -n "$LOKI_USER" && test -n "$LOKI_PASSWORD" || exit 1
            credential="$LOKI_USER:$LOKI_PASSWORD"
            credential="${credential//\\/\\\\}"
            credential="${credential//\"/\\\"}"
            printf 'user = "%s"\n' "$credential" |
                curl --config - -fsS --max-time 5 http://127.0.0.1:3101/ready >/dev/null
        )
        ;;
      storage|clarke|harmonics|ai)
        running "consumer-$role" "observer-$role" || return
        local started
        started=$(timeout 5s docker inspect --format '{{.State.StartedAt}}' "iec61850-consumer-$role-1") || return
        python3 - "$started" <<'PY'
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
try:
    ready = json.loads(Path("monitor/state/ready.json").read_text())
    observed = datetime.fromisoformat(ready["time_utc"])
    started_iso = re.sub(r"(\.\d{6})\d+(?=Z$)", r"\1", sys.argv[1])
    started = datetime.fromisoformat(started_iso.replace("Z", "+00:00"))
    valid = observed >= started and 0 <= (datetime.now(timezone.utc) - observed).total_seconds() < 10
except (OSError, ValueError, KeyError, TypeError):
    valid = False
if not valid:
    print("[READINESS] Kafka assignment or confirmed InfluxDB write is missing/stale", file=sys.stderr)
sys.exit(not valid)
PY
        ;;
      interface)
        running interface-back interface-front || return
        curl -fsS --max-time 5 http://127.0.0.1:8080/ >/dev/null &&
            curl -fsS --max-time 8 http://127.0.0.1:8080/api/v1/health >/dev/null
        ;;
    esac
}

if [[ "$mode" != --startup ]]; then
    systemctl is-active --quiet iec61850-node.service || { echo "[READINESS] node service inactive: $role" >&2; exit 2; }
fi
if ! probe; then
    echo "[READINESS] role=$role dependency or service check failed" >&2
    exit 3
fi
echo "[PASS] role=$role ready"
