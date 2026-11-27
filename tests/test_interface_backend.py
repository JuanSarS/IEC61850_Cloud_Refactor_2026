from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from consumers.harmonic_calc import HarmonicProcessor
from signal_processing.timestamps import rfc3339, timestamp_ns

ROOT = Path(__file__).resolve().parents[1]
START = timestamp_ns("2026-01-01T00:00:00.000000000Z")
END = START + 200_000_000
MP = "MOCK_GE_MU_4800"


class MockInflux:
    org = "example"
    bucket = "example"

    def __init__(self):
        self.flux = []
        self.raw = []
        self.spectra = []

    def query_stream(self, flux):
        self.flux.append(flux)
        if "schema.tagValues" in flux:
            selected = [{"result": "points", "_value": MP}, {"result": "consumer", "_value": "storage"}]
        elif "HarmonicSpectra" in flux:
            selected = self.spectra
        else:
            selected = self.raw
        return (SimpleNamespace(values=row) for row in selected)

    def ping(self):
        return True


@pytest.fixture
def backend(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "interface/back"))
    import app

    influx = MockInflux()
    for key in ("INFLUX_URL", "INFLUX_TOKEN", "INFLUX_ORG"):
        monkeypatch.setenv(key, "local-fixture")
    monkeypatch.setattr(app, "InfluxService", lambda **kwargs: influx)
    app_obj = app.create_app()
    app_obj.extensions["harmonic_service"].clock = lambda: END + 20_000_000
    return app_obj, influx


def _training_data():
    phases = np.array([0, -2 * np.pi / 3, 2 * np.pi / 3])
    proc = HarmonicProcessor()
    raw = []
    stored = []
    for i in range(975):
        ns = START + round(i * 10**9 / 4800)
        x = 2 * np.pi * 60 * i / 4800 + phases
        v = 120 * (np.cos(x) + .10 * np.cos(5 * x))
        a = 5 * (np.cos(x) + .15 * np.cos(7 * x))
        row = {"_time": rfc3339(ns), "sample_ns": ns, "MeasurePoint": MP}
        if i < 960:
            parts = {f"{kind}_Phase{phase}": float(value)
                     for kind, sample in (("V", v), ("I", a)) for phase, value in zip("ABC", sample)}
            parts.update(sample_index=i, sample_rate_hz=4800.0)
            raw.extend({**row, "_field": key, "_value": value} for key, value in parts.items())
        for point in proc({"MeasurePoint": MP, "timeStamp": rfc3339(ns), "sample_index": i,
                           "sample_rate_hz": 4800.0, "voltages": v, "currents": a}, 0):
            stored.append({**point._tags, "sample_ns": point._time, "_field": "spectrum", "_value": point._fields["spectrum"]})
    return raw, stored


def test_ondemand_matches_continuous_on_exact_samples(backend):
    app, influx = backend
    influx.raw, influx.spectra = _training_data()
    client = app.test_client()
    selected = client.post("/api/v1/harmonics/calculate", json={
        "measure_point": MP, "start_ns": str(START), "end_ns": str(END),
    })
    assert selected.status_code == 200, selected.json
    actual = selected.json
    saved = client.post("/api/v1/harmonics/stored", json={"measure_point": MP}).json
    assert actual == saved
    assert actual["window"]["start_ns"] == str(START)
    assert actual["window"]["received_samples"] == 960
    assert actual["window"]["quality"] == "valid"
    assert actual["channels"][0]["thd_percent"] == pytest.approx(10, abs=.0001)
    assert actual["channels"][3]["thd_percent"] == pytest.approx(15, abs=.0001)
    assert actual["channels"][0]["unit"] == "V" and actual["channels"][3]["unit"] == "A"
    assert 'sample_ns: int(v: r._time)' in influx.flux[0]
    assert 'aggregateWindow' not in influx.flux[0]


def test_stored_modes_skip_partial_and_keep_windows_coherent(backend):
    app, influx = backend
    _, old = _training_data()
    # A newer, partial window starts at the exact end of the available complete window.
    newer = []
    for row in old[:-1]:
        spec = json.loads(row["_value"])
        spec["window"]["start_ns"] = str(END)
        spec["window"]["end_ns"] = str(END + 200_000_000)
        newer.append({**row, "sample_ns": END + 200_000_000, "_value": json.dumps(spec)})
    influx.spectra = old + newer
    client = app.test_client()
    for payload in ({"scope": "latest"}, {"scope": "selection", "start_ns": str(START), "end_ns": str(END)},
                    {"scope": "historical", "timestamp_ns": "2025-12-31T19:00:00.2-05:00"}):
        result = client.post("/api/v1/harmonics/stored", json={"measure_point": MP, **payload}).json
        assert result["window"]["end_ns"] == str(END)
        assert len(result["channels"]) == 6
    assert client.post("/api/v1/harmonics/stored", json={
        "measure_point": MP, "scope": "historical", "timestamp_ns": str(END + 70_000_000),
    }).json["status"] == "no_data"


def test_harmonic_limits_busy_and_empty(backend):
    app, influx = backend
    client = app.test_client()
    selection = {"measure_point": MP, "start_ns": str(START), "end_ns": str(END)}
    assert client.post("/api/v1/harmonics/calculate", json=selection).json["status"] == "no_data"
    assert client.post("/api/v1/harmonics/calculate", json={**selection, "end_ns": str(START + 3_000_000_000)}).status_code == 413
    gate = app.extensions["harmonic_service"].gate
    gate.acquire()
    try:
        assert client.post("/api/v1/harmonics/calculate", json=selection).status_code == 429
    finally:
        gate.release()

    class Broken(MockInflux):
        def query_stream(self, flux):
            raise OSError("fixture details")
    app.extensions["harmonic_service"].influx = Broken()
    reply = client.post("/api/v1/harmonics/calculate", json=selection)
    assert reply.status_code == 502 and b"fixture details" not in reply.data


def test_raw_uses_integer_nanoseconds_and_metadata_uses_single_catalog_query(backend):
    app, influx = backend
    influx.raw = [dict(sample_ns=START + 17, _time=rfc3339(START + 17), _field="V_PhaseA",
                      _value=123.0, MeasurePoint=MP)]
    client = app.test_client()
    raw = client.post("/api/v1/series/query", json={
        "measurement": "Measurements", "fields": ["V_PhaseA"], "filters": {"MeasurePoint": MP},
        "mode": "raw", "start": rfc3339(START), "stop": rfc3339(END),
    }).json
    assert raw["series"][0]["epoch_us"] == [START // 1000]
    assert raw["series"][0]["epoch_sub_us_ns"] == [17]
    assert raw["series"][0]["unit"] == "V" and raw["series"][0]["values"] == [123.0]
    assert raw["aggregate"]["waveform_exact"]
    first = client.get("/api/v1/meta/schema")
    second = client.get("/api/v1/meta/schema?refresh=true")
    assert first.json == second.json
    assert first.json["measurements"]["Measurements"]["discovered_tag_values"]["MeasurePoint"] == [MP]
    assert sum("schema.tagValues" in q for q in influx.flux) == 1
