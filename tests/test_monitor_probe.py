import json
from pathlib import Path

from monitor import node_probe


def test_activity_uses_event_time_and_excludes_unrelated_payload():
    def event(stamp, count):
        return json.dumps(dict(schema="iec.activity.v1", role="consumer", component="storage", active=True,
                               time_utc=stamp, samples_processed=count, secret_example="should not parse"))
    old = event("2026-02-01T00:00:00.001234567Z", 12)
    new = event("2026-02-01T00:00:02.009876543Z", 24)
    data = {"status": "success", "data": {"result": [{"values": [["19", old], ["13", new]]}]}}
    [row] = node_probe.select_activity(data)
    assert row["samples_processed"] == 24
    assert "secret_example" not in row


def test_lag_keeps_unknown_offsets_distinct_from_zero():
    rows = node_probe.parse_lag("GROUP TOPIC PARTITION CURRENT-OFFSET LOG-END-OFFSET LAG CONSUMER-ID HOST CLIENT-ID\n"
                                "storage data 0 145 160 15 x y z\n"
                                "metrics data 1 40 40 0 x y z\n"
                                "harmonics data 1 - 160 - - - -\n")
    assert [row["lag_messages"] for row in rows] == [15, 0, None]


def test_latency_keeps_signed_ms_and_uses_exact_matching_tags():
    rows = node_probe.parse_latency(
        "_time,_field,_value,consumer,topic,partition\n"
        "2026-02-01T00:00:00.001000001Z,latency_ms,-3.1,storage,data,0\n"
        "2026-02-01T00:00:00.001000001Z,latency_origin,producer_kafka_enqueue,storage,data,0\n"
        "2026-02-01T00:00:00.001000001Z,consumer_received_utc,2026-02-01T00:00:00.002Z,storage,data,0\n"
        "2026-02-01T00:00:00.001000001Z,latency_origin,wrong_partition,storage,data,1\n"
    )
    assert rows == [dict(consumer="storage", topic="data", time_utc="2026-02-01T00:00:00.002Z",
                         latency_ms=-3.1, origin="producer_kafka_enqueue", age_clock="consumer_receive")]
