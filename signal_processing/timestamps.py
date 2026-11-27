"""Integer nanosecond timestamps for legacy Bogota and RFC 3339 inputs."""
from datetime import datetime, timezone
from functools import lru_cache
import re
from zoneinfo import ZoneInfo

SECOND_NS = 1_000_000_000
BOGOTA = ZoneInfo("America/Bogota")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
FRACTION = re.compile(
    r"^(\d{4}[-/]\d{2}[-/]\d{2}[T ]\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})?$"
)


@lru_cache(maxsize=256)
def _whole_second_ns(main: str, offset: str) -> int:
    if offset:
        value = datetime.fromisoformat(main.replace("/", "-") + ("+00:00" if offset == "Z" else offset))
    elif "/" in main:
        value = datetime.strptime(main, "%Y/%m/%d %H:%M:%S").replace(tzinfo=BOGOTA)
    else:
        # ISO timestamps must carry an offset to avoid interpreting local machine time.
        raise ValueError("ISO timestamps require a UTC offset")
    delta = value - EPOCH
    return (delta.days * 86400 + delta.seconds) * SECOND_NS


def timestamp_ns(raw: str, *, legacy_utc: bool = False) -> int:
    match = FRACTION.fullmatch(raw)
    if match is None:
        raise ValueError("Unsupported timestamp")
    main, digits, offset = match.groups()
    if "/" in main and legacy_utc and not offset:
        offset = "Z"
    fraction = int(digits.ljust(9, "0")) if digits else 0
    return _whole_second_ns(main, offset or "") + fraction


def rfc3339(ns: int) -> str:
    seconds, fraction = divmod(int(ns), SECOND_NS)
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{fraction:09d}Z"
