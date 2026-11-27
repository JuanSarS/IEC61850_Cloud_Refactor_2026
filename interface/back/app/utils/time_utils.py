import math
import re
from datetime import datetime, timezone
from typing import Optional, Tuple

RELATIVE_RE = re.compile(r"^-?\d+(us|ms|s|m|h|d|w)$")
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T")

UNIT_TO_US = {
    "us": 1,
    "ms": 1_000,
    "s": 1_000_000,
    "m": 60_000_000,
    "h": 3_600_000_000,
    "d": 86_400_000_000,
    "w": 604_800_000_000,
}


def parse_iso_to_epoch_us(value: str) -> int:
    clean = value.strip()
    if clean.endswith("Z"):
        clean = clean[:-1] + "+00:00"
    dt = datetime.fromisoformat(clean)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = dt.astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def duration_to_us(duration: str) -> int:
    if not RELATIVE_RE.match(duration):
        raise ValueError(f"Invalid relative duration: {duration}")
    value = int(duration[:-2] if duration.endswith("ms") or duration.endswith("us") else duration[:-1])
    if duration.endswith("us"):
        unit = "us"
    elif duration.endswith("ms"):
        unit = "ms"
    else:
        unit = duration[-1]
    return value * UNIT_TO_US[unit]


def normalize_time_param(value: Optional[str], fallback: str) -> Tuple[str, Optional[int]]:
    if value is None or str(value).strip() == "":
        return fallback, None

    text = str(value).strip()

    if text == "now()":
        return "now()", None

    if RELATIVE_RE.match(text):
        return text, None

    if text.isdigit():
        raw = int(text)
        if raw > 1_000_000_000_000_000:
            epoch_us = raw // 1_000
        elif raw > 1_000_000_000_000:
            epoch_us = raw
        else:
            epoch_us = raw * 1_000
        iso = datetime.fromtimestamp(epoch_us / 1_000_000, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        return f'time(v: "{iso}")', epoch_us

    if ISO_RE.match(text):
        epoch_us = parse_iso_to_epoch_us(text)
        iso = datetime.fromtimestamp(epoch_us / 1_000_000, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        return f'time(v: "{iso}")', epoch_us

    raise ValueError(f"Unsupported time format: {value}")


def expr_to_epoch_us(expr: str, now_epoch_us: int) -> int:
    if expr == "now()":
        return now_epoch_us

    if RELATIVE_RE.match(expr):
        return now_epoch_us + duration_to_us(expr)

    if expr.startswith('time(v: "') and expr.endswith('")'):
        iso = expr[len('time(v: "'):-2]
        return parse_iso_to_epoch_us(iso)

    raise ValueError(f"Cannot convert expression to epoch us: {expr}")


def ceil_to_125(value: int) -> int:
    if value <= 1:
        return 1
    exponent = math.floor(math.log10(value))
    base = 10 ** exponent
    normalized = value / base
    if normalized <= 1:
        step = 1
    elif normalized <= 2:
        step = 2
    elif normalized <= 5:
        step = 5
    else:
        step = 10
    return int(step * base)


def duration_us_to_flux(duration_us: int) -> str:
    units = [
        ("w", UNIT_TO_US["w"]),
        ("d", UNIT_TO_US["d"]),
        ("h", UNIT_TO_US["h"]),
        ("m", UNIT_TO_US["m"]),
        ("s", UNIT_TO_US["s"]),
        ("ms", UNIT_TO_US["ms"]),
        ("us", UNIT_TO_US["us"]),
    ]

    safe = max(1, duration_us)
    for suffix, factor in units:
        if safe >= factor and safe % factor == 0:
            return f"{safe // factor}{suffix}"
    return f"{safe}us"


def pick_aggregate_every(range_us: int, max_points: int) -> str:
    target = max(1, math.ceil(range_us / max(max_points, 1)))
    rounded = ceil_to_125(target)
    return duration_us_to_flux(rounded)
