#!/usr/bin/env python3
"""Read-only administrative probes run on the existing EC2 nodes through SSM."""
import argparse
import base64
import csv
from datetime import datetime, timezone
import io
import json
import math
import re
from pathlib import Path
import shutil
import subprocess
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROLES = ("storage", "metrics", "harmonics")


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def config(path):
    entries = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.lstrip().startswith("#"):
            entries[key.strip()] = value.strip().strip('"').strip("'")
    return entries


def read_url(url, headers, data=None):
    with urlopen(Request(url, data=data, headers=headers), timeout=8) as response:
        return response.read().decode("utf-8")


def event_time(value):
    if not isinstance(value, str):
        return None
    try:
        text = re.sub(r"(\.\d{6})\d+(?=Z|[+-]\d{2}:\d{2}$)", r"\1", value)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.timestamp() if dt.utcoffset() is not None else None
    except ValueError:
        return None


def select_activity(payload):
    if payload.get("status") != "success":
        raise RuntimeError("Loki query failed")
    latest = {}
    allowed = (
        "component", "role", "mode", "active", "time_utc", "samples_per_s", "kafka_messages_per_s",
        "captured_samples_per_s", "acked_samples_per_s", "samples_persisted_per_s",
        "samples_processed", "samples_persisted", "samples_captured", "samples_offered",
        "samples_acked", "samples_spooled", "samples_delivery_failed", "provisional_missing",
        "late_samples", "batch_size", "errors", "delivery_errors", "output_queue_dropped",
        "influx_points_persisted", "synthetic_dropped",
    )
    for stream in payload.get("data", {}).get("result", []):
        for stamp, text in stream.get("values", []):
            try:
                event = json.loads(text)
                component = event["component"]
                observed = event_time(event.get("time_utc"))
                if (event.get("schema") != "iec.activity.v1" or event.get("role") not in {"producer", "consumer"}
                        or not isinstance(component, str) or observed is None):
                    continue
                key = (observed, int(stamp))
                if component not in latest or key > latest[component][0]:
                    latest[component] = (key, {k: event[k] for k in allowed if k in event})
            except (ValueError, TypeError, KeyError):
                continue
    return [latest[name][1] for name in sorted(latest)]


def activity():
    cfg = config("config/consumers.env")
    auth = base64.b64encode((cfg["LOKI_USER"] + ":" + cfg["LOKI_PASSWORD"]).encode()).decode()
    params = urlencode({
        "query": '{app="iec_observer"}', "start": str(time.time_ns() - 120 * 10**9),
        "limit": 1000, "direction": "backward",
    })
    payload = json.loads(read_url("http://127.0.0.1:3101/loki/api/v1/query_range?" + params,
                                  {"Authorization": "Basic " + auth}))
    return select_activity(payload)


def parse_latency(body):
    points = {}
    for row in csv.DictReader(io.StringIO(body)):
        if row.get("_field") not in {"latency_ms", "consumer_received_utc", "latency_origin"}:
            continue
        key = (row["consumer"], row.get("topic"), row.get("partition"), row["_time"])
        points.setdefault(key, {})[row["_field"]] = row["_value"]
    latest = {}
    for (group, topic, _, sample_time), values in points.items():
        try:
            number = float(values["latency_ms"])
            ts = values.get("consumer_received_utc") or sample_time
            observed = event_time(ts)
            if not math.isfinite(number) or observed is None or (group in latest and observed <= latest[group][0]):
                continue
        except (ValueError, TypeError, KeyError):
            continue
        latest[group] = (observed, {
            "consumer": group, "topic": topic, "time_utc": ts, "latency_ms": number,
            "origin": values.get("latency_origin", "legacy"),
            "age_clock": "consumer_receive" if "consumer_received_utc" in values else "stored_point",
        })
    return [latest[name][1] for name in sorted(latest)]


def latency():
    cfg = config("config/influx.env")
    bucket = json.dumps(cfg["DOCKER_INFLUXDB_INIT_BUCKET"])
    flux = (
        'from(bucket: ' + bucket + ') |> range(start: -120s) '
        '|> filter(fn: (r) => r._measurement == "latency" and '
        '(r._field == "latency_ms" or r._field == "consumer_received_utc" or r._field == "latency_origin")) |> last()'
    )
    data = json.dumps({"query": flux, "dialect": {"header": True, "annotations": []}}).encode()
    url = "http://127.0.0.1:8086/api/v2/query?" + urlencode({"org": cfg["DOCKER_INFLUXDB_INIT_ORG"]})
    return parse_latency(read_url(url, {
        "Content-Type": "application/json", "Accept": "application/csv",
        "Authorization": "Token " + cfg["DOCKER_INFLUXDB_INIT_ADMIN_TOKEN"],
    }, data))


def output(*args, timeout=12):
    return subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout, encoding="utf-8", errors="replace").stdout


def parse_lag(text):
    rows = []
    for line in text.splitlines():
        columns = line.split()
        if len(columns) < 6 or columns[0] not in ROLES or not columns[2].isdigit():
            continue
        read, head, behind = (int(num) if num.isdigit() else None for num in columns[3:6])
        rows.append(dict(consumer=columns[0], topic=columns[1], partition=int(columns[2]),
                         current_offset=read, log_end_offset=head, lag_messages=behind))
    return rows


def lag():
    return parse_lag(output("docker", "exec", "iec61850-kafka-1", "kafka-consumer-groups.sh",
                            "--bootstrap-server", "localhost:9092", "--describe", "--timeout", "8000",
                            *(item for role in ROLES for item in ("--group", role))))


def cpu_counters():
    vals = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(vals), vals[3] + vals[4]


def resources():
    total_before, idle_before = cpu_counters()
    time.sleep(.25)
    total, idle = cpu_counters()
    values = {line.split(":")[0]: int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()}
    disk = shutil.disk_usage("/")
    inspected = {}
    container_ids = output("docker", "ps", "-aq", "--filter", "name=iec61850-").split()
    if container_ids:
        template = ('{"id":{{json .Id}},"name":{{json .Name}},"status":{{json .State.Status}},'
                    '"oom":{{json .State.OOMKilled}},"exit":{{json .State.ExitCode}},'
                    '"restarts":{{json .RestartCount}}}')
        inspected = {row["id"]: row for row in map(json.loads, output(
            "docker", "inspect", "--format", template, *container_ids).splitlines())}
        running = [key for key, row in inspected.items() if row["status"] == "running"]
        if running:
            for stats in map(json.loads, output(
                    "docker", "stats", "--no-stream", "--no-trunc", "--format", "{{json .}}", *running).splitlines()):
                if stats.get("ID") in inspected:
                    inspected[stats["ID"]].update(cpu=stats["CPUPerc"], memory=stats["MemUsage"],
                                                   block_io=stats.get("BlockIO"), pids=stats.get("PIDs"))
    for row in inspected.values():
        row.pop("id")
    return {
        "cpu_pct": round(100 * (1 - (idle - idle_before) / max(1, total - total_before)), 1),
        "ram_used_mib": round((values["MemTotal"] - values["MemAvailable"]) / 1024),
        "ram_total_mib": round(values["MemTotal"] / 1024),
        "disk_used_gib": round(disk.used / 1024**3, 1), "disk_total_gib": round(disk.total / 1024**3, 1),
        "disk_pct": round(100 * disk.used / disk.total, 1),
        "load": os_load(), "containers": list(inspected.values()),
    }


def os_load():
    return [float(part) for part in Path("/proc/loadavg").read_text().split()[:3]]


def main():
    probes = {"activity": activity, "latency": latency, "lag": lag, "resources": resources}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=probes)
    args = parser.parse_args()
    try:
        result = {"status": "ok", "data": probes[args.mode]()}
    except Exception as exc:
        # The remote output is saved as evidence. Do not include URL headers, credentials or raw stderr.
        result = {"status": "error", "message": f"{args.mode}: {type(exc).__name__}"}
    result["time_utc"] = utc_now()
    print(json.dumps(result, separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    main()
