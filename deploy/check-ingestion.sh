#!/usr/bin/env bash
set -euo pipefail
cd /opt/iec61850/IEC61850_Cloud_Refactor_2026
set -a; source config/influx.env; set +a
MEASURE_POINT="${1:-MOCK_GE_MU_4800}"
if [[ ! "$MEASURE_POINT" =~ ^[A-Za-z0-9_.-]+$ ]]; then echo 'Invalid MeasurePoint' >&2;exit 2;fi
for measurement in Measurements ClarkeMeasurements; do
  # Flux query counts samples stored in last 15 minutes; no secrets printed.
  QUERY="from(bucket:\"metrics\") |> range(start: -15m) |> filter(fn: (r) => r._measurement == \"${measurement}\" and r.MeasurePoint == \"${MEASURE_POINT}\" and r._field == \"V_PhaseA\") |> count()"
  if [ "$measurement" = "ClarkeMeasurements" ]; then
    QUERY="from(bucket:\"metrics\") |> range(start: -15m) |> filter(fn: (r) => r._measurement == \"${measurement}\" and r.MeasurePoint == \"${MEASURE_POINT}\" and r._field == \"alpha_v\") |> count()"
  fi
  OUTPUT=$(docker exec iec61850-influxdb-1 influx query --org "$DOCKER_INFLUXDB_INIT_ORG" --token "$DOCKER_INFLUXDB_INIT_ADMIN_TOKEN" --raw "$QUERY")
  echo "[${measurement}]"
  printf '%s\n' "$OUTPUT" | tail -n 4
  if ! printf '%s\n' "$OUTPUT" | grep -qF "$MEASURE_POINT"; then
    echo "[FAIL] No matching samples found in $measurement during last 15m" >&2
    exit 2
  fi
done
echo '[PASS] Electrical samples persisted in storage and Clarke measurements'
