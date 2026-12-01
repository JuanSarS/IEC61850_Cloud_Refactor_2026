#!/usr/bin/env python3
"""
sv_consumer_generic.py

Generic IEC 61850 Sampled Values (SV) Layer-2 consumer/subscriber.

Goals
-----
1) Receive IEC 61850 SV frames independently of a specific vendor.
2) Accept untagged, 802.1Q priority/VLAN-tagged and double-tagged Ethernet frames.
3) Parse the SV APDU using BER/TLV lengths instead of fixed byte offsets.
4) Support multiple ASDUs per Ethernet frame.
5) Preserve the raw sample block so an unknown dataset is never mis-decoded.
6) Optionally decode the common IEC 61850-9-2LE PhsMeas1 layout:
   Ia, Ib, Ic, In, Va, Vb, Vc, Vn, each as INT32 + 4-byte Quality.
7) Export one JSON object per Ethernet frame (JSON Lines), suitable for later
   forwarding to Kafka/cloud.

Important
---------
A truly generic SV receiver can parse transport/protocol metadata without knowing
the dataset. To convert the raw "sample" bytes into named engineering quantities,
you need either:
  - an agreed profile such as IEC 61850-9-2LE PhsMeas1, or
  - the SCL/CID/SCD dataset definition for that stream.

Live capture requires Scapy and packet-capture privileges:
    pip install scapy
On Windows, install Npcap and run the terminal as Administrator.

Examples
--------
List interfaces:
    python sv_consumer_generic.py --list-ifaces

Discover all SV streams for 10 seconds:
    python sv_consumer_generic.py --iface "Ethernet" --duration 10 --profile raw

Capture GE/9-2LE-compatible stream and write JSONL:
    python sv_consumer_generic.py --iface "Ethernet" --profile 9-2le \
        --duration 10 --jsonl ge_sv.jsonl

Filter a specific stream:
    python sv_consumer_generic.py --iface "Ethernet" --profile 9-2le \
        --appid 0x4000 --dst-mac 01:0c:cd:04:00:01 --duration 10

Replay a PCAP/PCAPNG:
    python sv_consumer_generic.py --pcap capture.pcapng --profile raw \
        --jsonl decoded.jsonl

Internal parser test (no network required):
    python sv_consumer_generic.py --self-test
"""

from __future__ import annotations

import argparse
import csv
import math
import os
import uuid
from zoneinfo import ZoneInfo
from datetime import timedelta
import base64
import json
import struct
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    from scapy.all import sniff, get_if_list, PcapReader
except Exception:
    sniff = None
    get_if_list = None
    PcapReader = None


SV_ETHERTYPE = 0x88BA
VLAN_ETHERTYPES = {0x8100, 0x88A8, 0x9100}

# IEC 61850-9-2 ASDU tags
TAG_SAV_PDU = 0x60
TAG_NO_ASDU = 0x80
TAG_SEQ_ASDU = 0xA2
TAG_ASDU = 0x30

ASDU_TAGS = {
    0x80: "svID",
    0x81: "datSet",
    0x82: "smpCnt",
    0x83: "confRev",
    0x84: "refrTm",
    0x85: "smpSynch",
    0x86: "smpRate",
    0x87: "sample",
    0x88: "smpMod",
    0x89: "t",
}


class SVParseError(Exception):
    pass


@dataclass
class VlanTag:
    pcp: int
    dei: int
    vid: int
    tpid: str


@dataclass
class EthernetSV:
    dst_mac: str
    src_mac: str
    vlans: List[VlanTag]
    payload: bytes


def _mac(b: bytes) -> str:
    return ":".join(f"{x:02x}" for x in b)


def _read_u16(b: bytes) -> int:
    return int.from_bytes(b, "big", signed=False)


def _read_uint(b: bytes) -> int:
    return int.from_bytes(b, "big", signed=False)


def _ber_length(data: bytes, pos: int, limit: Optional[int] = None) -> Tuple[int, int]:
    """
    Decode BER definite length.
    Returns (value_length, number_of_length_octets).
    """
    if limit is None:
        limit = len(data)
    if pos >= limit:
        raise SVParseError("Missing BER length")

    first = data[pos]
    if first < 0x80:
        return first, 1

    n = first & 0x7F
    if n == 0:
        raise SVParseError("Indefinite BER lengths are not supported")
    if n > 4:
        raise SVParseError(f"Unreasonable BER length field ({n} bytes)")
    if pos + 1 + n > limit:
        raise SVParseError("Truncated BER length")

    return int.from_bytes(data[pos + 1:pos + 1 + n], "big"), 1 + n


def _read_tlv(data: bytes, pos: int, limit: Optional[int] = None) -> Tuple[int, bytes, int]:
    """
    Return (tag, value, next_position).
    """
    if limit is None:
        limit = len(data)
    if pos >= limit:
        raise SVParseError("Missing TLV tag")

    tag = data[pos]
    pos += 1
    length, nlen = _ber_length(data, pos, limit)
    pos += nlen
    end = pos + length

    if end > limit:
        raise SVParseError(
            f"TLV 0x{tag:02x} length={length} exceeds available data "
            f"(pos={pos}, limit={limit})"
        )
    return tag, data[pos:end], end


def parse_ethernet_sv(frame: bytes) -> Optional[EthernetSV]:
    """
    Parse Ethernet + zero/one/multiple VLAN tags and return the IEC 61850 SV payload.
    Returns None when the final EtherType is not 0x88BA.
    """
    if len(frame) < 14:
        return None

    dst = _mac(frame[0:6])
    src = _mac(frame[6:12])

    pos = 12
    ethertype = _read_u16(frame[pos:pos + 2])
    pos += 2

    vlans: List[VlanTag] = []

    while ethertype in VLAN_ETHERTYPES:
        if len(frame) < pos + 4:
            raise SVParseError("Truncated VLAN header")

        tpid = ethertype
        tci = _read_u16(frame[pos:pos + 2])
        pos += 2

        pcp = (tci >> 13) & 0x7
        dei = (tci >> 12) & 0x1
        vid = tci & 0x0FFF

        vlans.append(VlanTag(pcp=pcp, dei=dei, vid=vid, tpid=f"0x{tpid:04x}"))

        ethertype = _read_u16(frame[pos:pos + 2])
        pos += 2

    if ethertype != SV_ETHERTYPE:
        return None

    if len(frame) <= pos:
        raise SVParseError("SV EtherType found but payload is empty")

    return EthernetSV(dst_mac=dst, src_mac=src, vlans=vlans, payload=frame[pos:])


def _decode_utc_time(raw: bytes) -> Optional[Dict[str, Any]]:
    """
    IEC 61850 UtcTime: 4 bytes seconds + 3 bytes fractional second + 1 byte quality.
    """
    if len(raw) != 8:
        return None

    seconds = int.from_bytes(raw[0:4], "big")
    fraction_raw = int.from_bytes(raw[4:7], "big")
    fraction = fraction_raw / float(1 << 24)
    ts = seconds + fraction

    try:
        iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        iso = None

    return {
        "iso_utc": iso,
        "epoch_seconds": ts,
        "time_quality_hex": f"0x{raw[7]:02x}",
        "raw_hex": raw.hex(),
    }


def parse_asdu(asdu_value: bytes, profile: str = "raw") -> Dict[str, Any]:
    """
    Parse one ASDU. Unknown tags are retained instead of crashing.
    """
    pos = 0
    result: Dict[str, Any] = {
        "unknown_fields": [],
    }

    while pos < len(asdu_value):
        tag, value, next_pos = _read_tlv(asdu_value, pos, len(asdu_value))
        pos = next_pos

        name = ASDU_TAGS.get(tag)

        if name == "svID":
            result["sv_id"] = value.decode("utf-8", errors="replace")
        elif name == "datSet":
            result["dataset"] = value.decode("utf-8", errors="replace")
        elif name == "smpCnt":
            result["smp_cnt"] = _read_uint(value)
        elif name == "confRev":
            result["conf_rev"] = _read_uint(value)
        elif name == "refrTm":
            result["refr_tm"] = _decode_utc_time(value) or {"raw_hex": value.hex()}
        elif name == "smpSynch":
            result["smp_synch"] = _read_uint(value)
        elif name == "smpRate":
            result["smp_rate"] = _read_uint(value)
        elif name == "smpMod":
            result["smp_mod"] = _read_uint(value)
        elif name == "t":
            result["t"] = _decode_utc_time(value) or {"raw_hex": value.hex()}
        elif name == "sample":
            result["sample_size_bytes"] = len(value)
            result["sample_hex"] = value.hex()
            result["sample_b64"] = base64.b64encode(value).decode("ascii")

            # Neutral, generic diagnostic view: signed INT32 words.
            # Do NOT infer semantic channel names from this alone.
            if len(value) % 4 == 0:
                result["sample_i32_words"] = [
                    int.from_bytes(value[i:i + 4], "big", signed=True)
                    for i in range(0, len(value), 4)
                ]

            if profile == "9-2le":
                result["decoded_9_2le"] = decode_9_2le_phsmeas1(value)
        else:
            result["unknown_fields"].append(
                {
                    "tag": f"0x{tag:02x}",
                    "length": len(value),
                    "value_hex": value.hex(),
                }
            )

    if not result["unknown_fields"]:
        result.pop("unknown_fields")

    return result


def decode_9_2le_phsmeas1(sample: bytes) -> Dict[str, Any]:
    """
    Decode the classic UCA IEC 61850-9-2LE PhsMeas1 layout.

    Layout:
      Ia, Ib, Ic, In, Va, Vb, Vc, Vn
    Each channel:
      INT32 instMag.i + 4-byte Quality

    Universal 9-2LE scaling:
      current: 1 mA / LSB  => raw * 0.001 A
      voltage: 10 mV / LSB => raw * 0.01 V

    This decoder is intentionally only enabled with --profile 9-2le.
    """
    if len(sample) != 64:
        return {
            "ok": False,
            "reason": f"Expected 64-byte 9-2LE PhsMeas1 sample block, got {len(sample)} bytes",
        }

    names = ["Ia", "Ib", "Ic", "In", "Va", "Vb", "Vc", "Vn"]
    channels = []

    for idx, name in enumerate(names):
        off = idx * 8
        raw_value = int.from_bytes(sample[off:off + 4], "big", signed=True)
        quality = sample[off + 4:off + 8]

        is_current = idx < 4
        scale = 0.001 if is_current else 0.01
        unit = "A" if is_current else "V"

        channels.append(
            {
                "name": name,
                "raw": raw_value,
                "value": raw_value * scale,
                "unit": unit,
                "quality_hex": quality.hex(),
            }
        )

    return {
        "ok": True,
        "assumption": "UCA IEC 61850-9-2LE PhsMeas1",
        "channels": channels,
    }


def parse_sv_apdu(sv_payload: bytes, profile: str = "raw") -> Dict[str, Any]:
    """
    Parse the 8-byte SV header + savPDU.
    """
    if len(sv_payload) < 8:
        raise SVParseError("SV payload shorter than 8-byte header")

    appid, declared_length, reserved1, reserved2 = struct.unpack(">HHHH", sv_payload[:8])

    # IEC 61850 SV length normally includes the 8-byte SV header.
    # Be tolerant of captures/publishers that provide extra trailing bytes.
    if declared_length >= 8:
        effective_end = min(len(sv_payload), declared_length)
    else:
        effective_end = len(sv_payload)

    pdu_bytes = sv_payload[8:effective_end]
    if not pdu_bytes:
        raise SVParseError("Missing savPDU")

    tag, sav_value, next_pos = _read_tlv(pdu_bytes, 0, len(pdu_bytes))
    if tag != TAG_SAV_PDU:
        raise SVParseError(f"Expected savPDU tag 0x60, found 0x{tag:02x}")

    result: Dict[str, Any] = {
        "appid": appid,
        "appid_hex": f"0x{appid:04x}",
        "declared_length": declared_length,
        "captured_sv_payload_length": len(sv_payload),
        "reserved1_hex": f"0x{reserved1:04x}",
        "reserved2_hex": f"0x{reserved2:04x}",
        "no_asdu_declared": None,
        "asdus": [],
    }

    pos = 0
    seq_value: Optional[bytes] = None
    outer_unknown = []

    while pos < len(sav_value):
        child_tag, child_value, child_next = _read_tlv(sav_value, pos, len(sav_value))
        pos = child_next

        if child_tag == TAG_NO_ASDU:
            result["no_asdu_declared"] = _read_uint(child_value)
        elif child_tag == TAG_SEQ_ASDU:
            seq_value = child_value
        else:
            # Keep optional/unknown savPDU fields instead of hard-failing.
            outer_unknown.append(
                {
                    "tag": f"0x{child_tag:02x}",
                    "length": len(child_value),
                    "value_hex": child_value.hex(),
                }
            )

    if outer_unknown:
        result["outer_unknown_fields"] = outer_unknown

    if seq_value is None:
        raise SVParseError("savPDU has no sequence-of-ASDU (tag 0xA2)")

    seq_pos = 0
    while seq_pos < len(seq_value):
        asdu_tag, asdu_value, asdu_next = _read_tlv(seq_value, seq_pos, len(seq_value))
        seq_pos = asdu_next

        if asdu_tag != TAG_ASDU:
            result.setdefault("sequence_unknown_fields", []).append(
                {
                    "tag": f"0x{asdu_tag:02x}",
                    "length": len(asdu_value),
                    "value_hex": asdu_value.hex(),
                }
            )
            continue

        result["asdus"].append(parse_asdu(asdu_value, profile=profile))

    result["no_asdu_parsed"] = len(result["asdus"])
    result["no_asdu_matches"] = (
        result["no_asdu_declared"] is None
        or result["no_asdu_declared"] == result["no_asdu_parsed"]
    )

    return result


def parse_sv_ethernet_frame(
    frame: bytes,
    capture_time: Optional[float] = None,
    profile: str = "raw",
) -> Optional[Dict[str, Any]]:
    eth = parse_ethernet_sv(frame)
    if eth is None:
        return None

    sv = parse_sv_apdu(eth.payload, profile=profile)

    if capture_time is None:
        capture_time = time.time()
    capture_ns = round(capture_time * 1_000_000_000)

    capture_dt = datetime.fromtimestamp(float(capture_time), tz=timezone.utc)

    return {
        "schema": "iec61850.sv.frame.v1",
        "capture_time_utc": capture_dt.isoformat(),
        "capture_timestamp_epoch_ns": int(capture_ns),
        "ethernet": {
            "dst_mac": eth.dst_mac,
            "src_mac": eth.src_mac,
            "ethertype": "0x88ba",
            "vlans": [asdict(v) for v in eth.vlans],
        },
        "sv": sv,
    }


def _appid_arg(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    return int(value, 0)


def _normalize_mac(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    return value.lower().replace("-", ":")


def frame_matches_filters(
    obj: Dict[str, Any],
    appid: Optional[int],
    dst_mac: Optional[str],
    sv_id: Optional[str],
) -> bool:
    if appid is not None and obj["sv"]["appid"] != appid:
        return False

    if dst_mac is not None and obj["ethernet"]["dst_mac"] != dst_mac:
        return False

    if sv_id is not None:
        if not any(a.get("sv_id") == sv_id for a in obj["sv"]["asdus"]):
            return False

    return True




# --- Minimal Kafka compatibility layer (the IEC 61850 parser above is unchanged) ---
KAFKA_MESSAGE_MAX_BYTES = 16_000_000


class KafkaOutput:
    """Kafka gateway: logical samples -> configurable envelopes; local producer only.

    Counts are published on a lightweight Kafka telemetry topic once per second.
    The observer hub, NOT this process, forwards monitoring events to Loki.
    """
    def __init__(self, bootstrap, topic, include_raw=False, batch_size=1, observer_topic="iec-observer"):
        import socket
        from confluent_kafka import Producer
        from producer.batching import SampleBatchBuffer
        self.producer = Producer({
            "bootstrap.servers": bootstrap,
            "client.id": "sv-local",
            "queue.buffering.max.messages": 100000,
            "message.max.bytes": KAFKA_MESSAGE_MAX_BYTES,
            "queue.buffering.max.kbytes": 32768,
            "enable.idempotence": True,
            "delivery.timeout.ms": 45000,
            "compression.type": "gzip",
            "linger.ms": 10,
        })
        self.topic = topic
        self.observer_topic = observer_topic
        self.include_raw = include_raw
        self.batch_size = batch_size
        self.source_name = "unknown"
        self.producer_id = f"local-{socket.gethostname()}-{os.getpid()}"
        self.delivery_errors = 0
        self.samples_captured = 0
        self.samples_delivery_failed = 0
        self.synthetic_dropped = 0
        self.samples_decoded = 0
        self.last_message_bytes = 0
        from producer.sv_clock import SampleClock
        self.clock = SampleClock()
        self.capture_stats = {}
        self.sv_missing = 0
        self.samples_offered = 0
        self.messages_offered = 0
        self.samples_acked = 0
        self._last_metrics = time.monotonic()
        self._last_samples = 0
        self._last_captured = 0
        self._last_messages = 0
        self._last_acked = 0
        self.batch = SampleBatchBuffer(batch_size, self._emit_data)

    def _delivery(self, error, message, count):
        if error:
            self.delivery_errors += 1
            self.samples_delivery_failed += count
            print(f"[kafka-delivery-error] {error}", file=sys.stderr)
        else:
            self.samples_acked += count

    def _produce(self, topic, payload, callback=None, key=None):
        for attempt in range(30):
            try:
                self.producer.produce(topic, payload, key=key, on_delivery=callback)
                self.producer.poll(0)
                return
            except BufferError:
                self.producer.poll(0.2)
        raise BufferError('Kafka producer queue full after retries')

    def _emit_data(self, message, count):
        message["producerKafkaEnqueueTime"] = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        payload = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.last_message_bytes = len(payload)
        if len(payload) > KAFKA_MESSAGE_MAX_BYTES - 1024:
            raise ValueError("Kafka payload too large; reduce --batch-size or omit raw SV data")
        self._produce(
            self.topic, payload,
            callback=lambda error, msg, n=count: self._delivery(error, msg, n),
            key=str(message.get('MeasurePoint', 'UNKNOWN')).encode(),
        )
        self.messages_offered += 1
        self.samples_offered += count

    def _heartbeat(self, active=True, force=False):
        now = time.monotonic()
        elapsed = now - self._last_metrics
        if not force and elapsed < 1.0:
            return
        if elapsed <= 0:
            elapsed = 1e-9
        metric = {
            "schema": "iec.activity.v1", "role": "producer", "component": self.producer_id,
            "mode": self.source_name, "active": bool(active),
            "samples_per_s": round((self.samples_offered-self._last_samples)/elapsed, 2),
            "captured_samples_per_s": round((self.samples_captured-self._last_captured)/elapsed, 2),
            "samples_captured": self.samples_captured, "samples_offered": self.samples_offered,
            "samples_acked": self.samples_acked, "samples_delivery_failed": self.samples_delivery_failed,
            "synthetic_dropped": self.synthetic_dropped,
            "provisional_missing": self.sv_missing if self.source_name == "sv" else None,
            "kafka_messages_per_s": round((self.messages_offered-self._last_messages)/elapsed, 2),
            "acked_samples_per_s": round((self.samples_acked-self._last_acked)/elapsed, 2),
            "batch_size": self.batch_size, "delivery_errors": self.delivery_errors,
            "time_utc": datetime.now(timezone.utc).isoformat(),
        }
        metric.update(self.capture_stats)
        metric["samples_decoded"] = self.samples_decoded
        metric["last_message_bytes"] = self.last_message_bytes
        metric["pending_samples"] = self.samples_captured-self.samples_acked-self.samples_delivery_failed
        metric["duplicates"] = self.clock.duplicates
        metric["out_of_order"] = self.clock.reordered
        try:
            self._produce(self.observer_topic, json.dumps(metric, separators=(",", ":")).encode('utf8'),
                          key=self.producer_id.encode())
        except Exception as exc:
            print(f'[observer-warning] unable to publish metrics: {exc}', file=sys.stderr)
        print('[producer-rate] ' + json.dumps(metric, ensure_ascii=False))
        self._last_samples = self.samples_offered
        self._last_captured = self.samples_captured
        self._last_messages = self.messages_offered
        self._last_acked = self.samples_acked
        self._last_metrics = now

    def publish(self, obj):
        asdus = obj["sv"]["asdus"]
        captured = datetime.fromisoformat(obj["capture_time_utc"].replace("Z", "+00:00"))
        last_counts = {a.get("sv_id"): a.get("smp_cnt") for a in asdus}
        for asdu in asdus:
            decoded = asdu.get("decoded_9_2le", {})
            if not decoded.get("ok"):
                continue
            self.samples_decoded += 1
            channels = {ch["name"]: ch for ch in decoded["channels"]}
            last, count = last_counts[asdu.get("sv_id")], asdu.get("smp_cnt")
            distance = max(0,last-count) if last is not None and count is not None else 0
            local = (captured - timedelta(seconds=distance / 4800)).astimezone(ZoneInfo("America/Bogota"))
            origin = "PC_CAPTURE_SV_OFFSET_UNVERIFIED" if distance else "PC_CAPTURE_UNVERIFIED"
            stream = (obj["ethernet"]["src_mac"], obj["sv"]["appid"], asdu.get("sv_id"))
            timing = {}
            if (stream[1:] == (0x4001,"MU01_MU01") and asdu.get("smp_rate") == 80
                    and count is not None and 0 <= count < 4800):
                timing = self.clock.observe(stream, asdu.get("conf_rev"), count,obj["capture_timestamp_epoch_ns"])
                if timing is None:
                    continue
                self.sv_missing += timing["missing_before"]
                origin = "SV_COUNTER_PC_ANCHOR_UNVERIFIED"
            elif stream[1:] == (0x4001,"MU01_MU01") and stream in self.clock.streams:
                # Force a segment boundary if the verified rate/counter profile returns.
                self.clock.streams[stream].revision = -1
            message = {
                "timeStamp": local.strftime("%Y/%m/%d %H:%M:%S.%f"),
                "producerSentTime": datetime.now(timezone.utc).strftime("%Y/%m/%d %H:%M:%S.%f"),
                "message_id": str(uuid.uuid4()),
                "MeasurePoint": asdu.get("sv_id", "SV_UNKNOWN"),
                "currents": [channels[n]["value"] for n in ("Ia", "Ib", "Ic")],
                "voltages": [channels[n]["value"] for n in ("Va", "Vb", "Vc")],
                "source_type": "iec61850_sv", "is_test": False,
                "timestamp_origin": origin, "timestamp_validated": False,
                **timing,
                "capture_timestamp_epoch_ns": obj["capture_timestamp_epoch_ns"],
                "smpCnt": count, "smpSynch": asdu.get("smp_synch"),
                "sv_metadata": {
                    "capture_time_utc": obj["capture_time_utc"],
                    "appid_hex": obj["sv"]["appid_hex"],
                    "sv_id": asdu.get("sv_id"), "dataset": asdu.get("dataset"),
                    "smp_cnt": asdu.get("smp_cnt"), "smp_synch": asdu.get("smp_synch"),
                    "conf_rev": asdu.get("conf_rev"), "ethernet": obj["ethernet"],
                    "quality_hex": {n: channels[n]["quality_hex"] for n in channels},
                },
            }
            if self.include_raw:
                message["sv_raw"] = obj["sv"]
            if timing:
                from signal_processing.timestamps import rfc3339
                message["timeStamp"] = rfc3339(timing["sample_timestamp_epoch_ns"])
            self.send(message)

    def note_synthetic_drop(self):
        self.samples_captured += 1
        self.synthetic_dropped += 1

    def send(self, message):
        self.samples_captured += 1
        self.batch.add(message)
        self._heartbeat()

    def close(self):
        self.batch.flush()
        self.producer.flush(30)
        self._heartbeat(active=False, force=True)
        waiting = self.producer.flush(15)
        if waiting or self.delivery_errors:
            raise RuntimeError(f"Kafka incomplete: queued={waiting}, delivery_errors={self.delivery_errors}")


def run_test_signal(output, count=240, rate=240, hz=47.0):
    if output is None:
        raise SystemExit("--test requires --kafka-bootstrap")
    if rate <= 0 or count < 1 or hz <= 0:
        raise SystemExit("--test-rate, --test-count, and --test-frequency must be positive")
    print(f"Synthetic test: {count} samples, {rate} samples/s, {hz} Hz; labeled TEST_SYNTHETIC")
    start = time.perf_counter()
    for i in range(count):
        t = i / rate
        va = 120 * math.sin(2 * math.pi * hz * t)
        ia = 1.0 * math.sin(2 * math.pi * hz * t)
        output.send({
            "timeStamp": datetime.now(ZoneInfo("America/Bogota")).strftime("%Y/%m/%d %H:%M:%S.%f"),
            "producerSentTime": datetime.now(timezone.utc).strftime("%Y/%m/%d %H:%M:%S.%f"),
            "message_id": str(uuid.uuid4()), "MeasurePoint": "TEST_SYNTHETIC",
            "voltages": [va, 120 * math.sin(2 * math.pi * hz * t - 2 * math.pi / 3), 120 * math.sin(2 * math.pi * hz * t + 2 * math.pi / 3)],
            "currents": [ia, math.sin(2 * math.pi * hz * t - 2 * math.pi / 3), math.sin(2 * math.pi * hz * t + 2 * math.pi / 3)],
            "source_type": "synthetic_test", "is_test": True, "test_frequency_hz": hz,
        })
        delay = start + (i + 1) / rate - time.perf_counter()
        if delay > 0:
            time.sleep(delay)


def run_csv_source(path, output, rate=4800):
    if output is None:
        raise SystemExit("--csv requires --kafka-bootstrap")
    with Path(path).open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        start = time.perf_counter()
        for i, row in enumerate(reader):
            is_export = "V_PhaseA" in row and "I_PhaseA" in row
            currents = [float(row[f"I_Phase{ph}"]) for ph in "ABC"] if is_export else [float(row[f"STATION_A:Phase{ph}.Current"]) for ph in "ABC"]
            voltages = [float(row.get(f"V_Phase{ph}", 0)) for ph in "ABC"]
            ts = row.get("timeStamp") or row.get("Timestamp")
            # CSV legacy timestamps are interpreted as Bogota local time by existing consumers.
            if not ts:
                ts = datetime.now(ZoneInfo("America/Bogota")).strftime("%Y/%m/%d %H:%M:%S.%f")
            output.send({"timeStamp": ts, "producerSentTime": datetime.now(timezone.utc).strftime("%Y/%m/%d %H:%M:%S.%f"),
                         "message_id": str(uuid.uuid4()), "MeasurePoint": str(row.get("MeasurePoint") or "STATION_A"),
                         "voltages": voltages, "currents": currents, "source_type": "csv", "is_test": True})
            if rate > 0:
                delay = start + (i + 1) / rate - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)

class Consumer:
    def __init__(
        self,
        profile: str,
        jsonl: Optional[Path],
        appid: Optional[int],
        dst_mac: Optional[str],
        sv_id: Optional[str],
        print_first: int,
        stats_every: int,
        kafka_output=None,
    ):
        self.profile = profile
        self.jsonl = jsonl
        self.appid = appid
        self.dst_mac = dst_mac
        self.sv_id = sv_id
        self.print_first = max(0, print_first)
        self.stats_every = max(1, stats_every)
        self.kafka_output = kafka_output

        self.seen = 0
        self.accepted = 0
        self.errors = 0
        self.started = time.time()
        self.streams: Dict[Tuple[Any, ...], Dict[str, Any]] = {}

        self._fh = None
        if self.jsonl:
            self.jsonl.parent.mkdir(parents=True, exist_ok=True)
            self._fh = self.jsonl.open("w", encoding="utf-8")

    def close(self):
        if self._fh:
            self._fh.flush()
            self._fh.close()
            self._fh = None

    def _stream_key(self, obj: Dict[str, Any], asdu: Dict[str, Any]) -> Tuple[Any, ...]:
        return (
            obj["ethernet"]["src_mac"],
            obj["ethernet"]["dst_mac"],
            obj["sv"]["appid"],
            asdu.get("sv_id"),
            asdu.get("dataset"),
        )

    def _learn_streams(self, obj: Dict[str, Any]):
        for asdu in obj["sv"]["asdus"]:
            key = self._stream_key(obj, asdu)
            if key not in self.streams:
                self.streams[key] = {
                    "src_mac": obj["ethernet"]["src_mac"],
                    "dst_mac": obj["ethernet"]["dst_mac"],
                    "vlans": obj["ethernet"]["vlans"],
                    "appid_hex": obj["sv"]["appid_hex"],
                    "sv_id": asdu.get("sv_id"),
                    "dataset": asdu.get("dataset"),
                    "conf_rev": asdu.get("conf_rev"),
                    "smp_rate": asdu.get("smp_rate"),
                    "smp_mod": asdu.get("smp_mod"),
                    "smp_synch": asdu.get("smp_synch"),
                    "sample_size_bytes": asdu.get("sample_size_bytes"),
                    "no_asdu_per_frame": obj["sv"]["no_asdu_parsed"],
                }
                print("\n[NEW SV STREAM]")
                print(json.dumps(self.streams[key], indent=2, ensure_ascii=False))

    def handle_bytes(self, frame: bytes, capture_time: Optional[float] = None):
        self.seen += 1
        try:
            obj = parse_sv_ethernet_frame(frame, capture_time, profile=self.profile)
            if obj is None:
                return

            if not frame_matches_filters(
                obj, self.appid, self.dst_mac, self.sv_id
            ):
                return

            self.accepted += 1
            if self.sv_id:
                obj["sv"]["asdus"] = [a for a in obj["sv"]["asdus"] if a.get("sv_id") == self.sv_id]
            self._learn_streams(obj)
            if self.kafka_output:
                try:
                    self.kafka_output.publish(obj)
                except Exception as exc:
                    raise RuntimeError("SV publication failed") from exc

            if self._fh:
                self._fh.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")

            if self.accepted <= self.print_first:
                print(f"\n[SV FRAME {self.accepted}]")
                print(json.dumps(obj, indent=2, ensure_ascii=False))

            if self.accepted % self.stats_every == 0:
                elapsed = max(time.time() - self.started, 1e-9)
                print(
                    f"[stats] accepted={self.accepted} errors={self.errors} "
                    f"rate={self.accepted/elapsed:.1f} SV frames/s "
                    f"streams={len(self.streams)}"
                )

        except RuntimeError:
            raise
        except Exception as exc:
            self.errors += 1
            if self.errors <= 10:
                print(f"[parse-error] {exc}", file=sys.stderr)

    def summary(self):
        elapsed = max(time.time() - self.started, 1e-9)
        print("\n=== SUMMARY ===")
        print(f"Accepted SV frames : {self.accepted}")
        print(f"Parse errors       : {self.errors}")
        print(f"Observed streams   : {len(self.streams)}")
        print(f"Elapsed            : {elapsed:.3f} s")
        print(f"Average SV fps     : {self.accepted/elapsed:.1f}")
        if self.jsonl:
            print(f"JSONL              : {self.jsonl}")


def _frame_is_sv(pkt) -> bool:
    try:
        return parse_ethernet_sv(bytes(pkt)) is not None
    except Exception:
        return False


def run_live(args, consumer: Consumer):
    if sniff is None:
        raise SystemExit("Scapy is not installed. Run: pip install scapy")

    # Covers untagged, one VLAN tag and common QinQ/double-tag captures.
    bpf = (
        "ether proto 0x88ba or "
        "(vlan and ether proto 0x88ba) or "
        "(vlan and vlan and ether proto 0x88ba)"
    )

    def handler(pkt):
        ts = float(getattr(pkt, "time", time.time()))
        consumer.handle_bytes(bytes(pkt), ts)

    print(f"Capturing on interface: {args.iface}")
    print(f"Profile: {args.profile}")
    print("Kernel filter:", bpf)
    if os.name == "nt":
        from producer.sv_capture import capture
        return capture(args, consumer, bpf)

    sniff_kwargs = {
        "iface": args.iface,
        "prn": handler,
        "store": False,
        "timeout": args.duration,
    }
    if args.count and args.count > 0:
        sniff_kwargs["count"] = args.count

    try:
        sniff(filter=bpf, **sniff_kwargs)
    except Exception as exc:
        print(
            f"[warning] BPF filter failed ({exc}). Retrying with Scapy lfilter; "
            "this may consume more CPU.",
            file=sys.stderr,
        )
        sniff(lfilter=_frame_is_sv, **sniff_kwargs)


def run_pcap(args, consumer: Consumer):
    if PcapReader is None:
        raise SystemExit("Scapy is not installed. Run: pip install scapy")

    path = Path(args.pcap)
    print(f"Replaying: {path}")

    count = 0
    with PcapReader(str(path)) as reader:
        for pkt in reader:
            ts = float(getattr(pkt, "time", time.time()))
            consumer.handle_bytes(bytes(pkt), ts)
            count += 1
            if args.count and args.count > 0 and consumer.accepted >= args.count:
                break


# -------------------------
# Self-test packet builders
# -------------------------

def _enc_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _tlv(tag: int, value: bytes) -> bytes:
    return bytes([tag]) + _enc_len(len(value)) + value


def _sample_block(seed: int = 0) -> bytes:
    # 8 values, each INT32 + 4-byte Quality.
    vals = [
        1000 + seed, 2000 + seed, 3000 + seed, 0,
        12000 + seed, -6000 - seed, 3000 + seed, 0,
    ]
    out = bytearray()
    for v in vals:
        out += int(v).to_bytes(4, "big", signed=True)
        out += b"\x00\x00\x00\x00"
    return bytes(out)


def _asdu(smp_cnt: int, sv_id: str = "TESTMU01", include_dataset: bool = False) -> bytes:
    body = bytearray()
    body += _tlv(0x80, sv_id.encode())
    if include_dataset:
        body += _tlv(0x81, b"IEDMU01/LLN0.PhsMeas1")
    body += _tlv(0x82, smp_cnt.to_bytes(2, "big"))
    body += _tlv(0x83, (1).to_bytes(4, "big"))
    body += _tlv(0x85, b"\x02")
    body += _tlv(0x87, _sample_block(smp_cnt))
    return _tlv(0x30, bytes(body))


def _build_test_frame(no_asdu: int, vlan: bool) -> bytes:
    seq = b"".join(_asdu(i, include_dataset=(i == 0)) for i in range(no_asdu))
    sav = _tlv(0x60, _tlv(0x80, bytes([no_asdu])) + _tlv(0xA2, seq))
    sv_header = struct.pack(">HHHH", 0x4000, 8 + len(sav), 0, 0)
    sv_payload = sv_header + sav

    dst = bytes.fromhex("010ccd040001")
    src = bytes.fromhex("001122334455")

    if vlan:
        # PCP=4, DEI=0, VID=0 (priority-tagged frame)
        tci = (4 << 13) | 0
        eth = dst + src + struct.pack(">H", 0x8100) + struct.pack(">H", tci)
        eth += struct.pack(">H", SV_ETHERTYPE)
    else:
        eth = dst + src + struct.pack(">H", SV_ETHERTYPE)

    return eth + sv_payload


def self_test() -> int:
    tests = [
        ("untagged_1_asdu", _build_test_frame(1, vlan=False), 1),
        ("vlan_1_asdu", _build_test_frame(1, vlan=True), 1),
        ("vlan_8_asdu", _build_test_frame(8, vlan=True), 8),
    ]

    for name, frame, expected_asdu in tests:
        obj = parse_sv_ethernet_frame(frame, profile="9-2le")
        assert obj is not None, name
        assert obj["sv"]["appid"] == 0x4000, name
        assert obj["sv"]["no_asdu_parsed"] == expected_asdu, name
        assert obj["sv"]["no_asdu_matches"], name
        if "vlan" in name:
            assert obj["ethernet"]["vlans"][0]["pcp"] == 4, name
        assert obj["sv"]["asdus"][0]["decoded_9_2le"]["ok"], name
        assert obj["sv"]["asdus"][0]["decoded_9_2le"]["channels"][0]["value"] == 1.0, name
        assert obj["sv"]["asdus"][0]["decoded_9_2le"]["channels"][4]["value"] == 120.0, name
        print(f"[PASS] {name}")

    print("All self-tests passed.")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    from producer.runtime_config import load_producer_env
    loaded = load_producer_env()
    if loaded:
        print(f'[LOCAL CONFIG] {loaded}')
    p = argparse.ArgumentParser(
        description="Generic IEC 61850 Sampled Values (SV) consumer/subscriber"
    )

    source = p.add_mutually_exclusive_group()
    source.add_argument("--iface", help="Network interface for live capture")
    source.add_argument("--pcap", help="PCAP/PCAPNG file to replay")
    source.add_argument("--test", action="store_true", help="Publish visibly labeled synthetic sine samples")
    source.add_argument("--csv", help="Replay CSV measurements to Kafka")
    source.add_argument("--dummy-4800", action="store_true", help="Local only: synthesize 4800 logical samples/s")
    source.add_argument("--comtrade", action="store_true", help="Interactive COMTRADE folder replay")

    p.add_argument(
        "--profile",
        choices=["raw", "9-2le"],
        default="raw",
        help="raw = protocol-generic; 9-2le = decode PhsMeas1 Ia..Vn",
    )
    p.add_argument("--duration", type=float, default=None, help="Live capture duration in seconds")
    p.add_argument("--count", type=int, default=0, help="Stop after N packets/accepted frames when possible")
    p.add_argument("--jsonl", type=Path, help="Write decoded frames as JSON Lines")
    p.add_argument("--appid", type=_appid_arg, help="Filter APPID, e.g. 0x4000")
    p.add_argument("--dst-mac", type=_normalize_mac, help="Filter destination multicast MAC")
    p.add_argument("--sv-id", help="Filter ASDU svID")
    p.add_argument("--print-first", type=int, default=3, help="Pretty-print first N accepted frames")
    p.add_argument("--stats-every", type=int, default=1000, help="Print statistics every N accepted frames")
    p.add_argument("--list-ifaces", action="store_true", help="List Scapy interfaces and exit")
    p.add_argument("--self-test", action="store_true", help="Run parser self-tests and exit")
    p.add_argument("--require-kafka", action="store_true", help="Fail if no broker is configured")
    p.add_argument("--queue-seconds", type=int, choices=range(1,31), default=15)
    p.add_argument("--kafka-bootstrap", default=os.getenv("KAFKA_BOOTSTRAP"), help="Kafka host:9093 (optional for SV/PCAP; required for --test/--csv)")
    p.add_argument("--kafka-topic", default=os.getenv("DEFAULT_TOPIC", "CWSproyect"))
    p.add_argument("--include-sv-raw", action="store_true", help="Include full SV decoder output in Kafka messages")
    p.add_argument("--test-count", type=int, default=240)
    p.add_argument("--test-rate", type=float, default=240.0)
    p.add_argument("--test-frequency", type=float, default=47.0)
    p.add_argument("--csv-rate", type=float, default=4800.0)
    p.add_argument("--batch-size", type=int, default=1,
                   help="Logical samples per Kafka message: 1, 100, 4800, etc. (1..4800)")
    p.add_argument("--observer-topic", default=os.getenv("OBSERVER_TOPIC", "iec-observer"))
    p.add_argument("--comtrade-dir", default=str(Path(__file__).resolve().parent / "producer" / "comtrades"))
    p.add_argument("--comtrade-file", default=None, help="Noninteractive .cfg filename within --comtrade-dir")
    p.add_argument("--comtrade-loop", action="store_true", help="Repeat the selected COMTRADE until Ctrl+C")
    p.add_argument("--comtrade-rate", type=float, default=4800.0, help="Replay samples/s after anti-aliasing resampling (default: 4800)")
    p.add_argument("--dummy-duration", type=float, default=10.0, help="Seconds of mock streaming (default 10)")
    p.add_argument("--dummy-scenario", choices=["fault", "harmonics", "mixed"], default="mixed")
    p.add_argument("--dummy-profile", choices=["steady", "variable"], default="steady")
    return p


def main() -> int:
    args = build_arg_parser().parse_args()
    if args.require_kafka and not args.kafka_bootstrap:
        raise SystemExit("Missing KAFKA_BOOTSTRAP for SV publication")

    if args.self_test:
        return self_test()

    if args.list_ifaces:
        if get_if_list is None:
            raise SystemExit("Scapy is not installed. Run: pip install scapy")
        for iface in get_if_list():
            print(iface)
        if os.name == "nt":
            from scapy.all import conf
            print(conf.ifaces)
        return 0

    if not (args.iface or args.pcap or args.test or args.csv or args.dummy_4800 or args.comtrade):
        raise SystemExit("Choose --iface, --pcap, --test, --csv, --dummy-4800 or --comtrade")
    if args.kafka_bootstrap and (args.iface or args.pcap) and args.profile != "9-2le":
        raise SystemExit("Kafka consumers require 9-2le channels; specify --profile 9-2le. Raw remains available via --jsonl")
    if not 1 <= args.batch_size <= 4800:
        raise SystemExit("--batch-size must be between 1 and 4800")
    kafka_output = KafkaOutput(args.kafka_bootstrap, args.kafka_topic, args.include_sv_raw,
                               batch_size=args.batch_size, observer_topic=args.observer_topic) if args.kafka_bootstrap else None
    if kafka_output:
        kafka_output.source_name = ('comtrade' if args.comtrade else 'mock' if args.dummy_4800 else
                                    'csv' if args.csv else 'test' if args.test else 'sv')

    consumer = Consumer(
        profile=args.profile,
        jsonl=args.jsonl,
        appid=args.appid,
        dst_mac=args.dst_mac,
        sv_id=args.sv_id,
        print_first=args.print_first,
        stats_every=args.stats_every,
        kafka_output=kafka_output,
    )

    try:
        if args.test:
            run_test_signal(kafka_output, args.test_count, args.test_rate, args.test_frequency)
        elif args.csv:
            run_csv_source(args.csv, kafka_output, args.csv_rate)
        elif args.comtrade:
            from producer.comtrade_source import run_comtrade_replay
            run_comtrade_replay(kafka_output, args.comtrade_dir, args.comtrade_file, args.comtrade_rate, loop=args.comtrade_loop)
        elif args.dummy_4800:
            from producer.dummy_4800 import run_dummy_4800
            run_dummy_4800(kafka_output, args.dummy_duration, args.dummy_scenario, args.dummy_profile)
        elif args.pcap:
            run_pcap(args, consumer)
        else:
            run_live(args, consumer)
    except KeyboardInterrupt:
        print("\nInterrupted by user.")
    finally:
        consumer.close()
        if kafka_output:
            kafka_output.close()
        consumer.summary()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
