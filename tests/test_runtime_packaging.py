from pathlib import Path
from types import SimpleNamespace
import json
import math
import shutil
import zipfile

import pytest

from deploy.package import CONFIG_FILES, OPTIONAL_AI_FILES, RUNTIME_FILES, build_bundle, init_runtime_config

ROOT = Path(__file__).resolve().parents[1]


def populate_examples(folder):
    (folder / "config").mkdir()
    for name in CONFIG_FILES:
        shutil.copyfile(ROOT / "config" / (name + ".example"), folder / "config" / (name + ".example"))


def test_partial_config_reuses_credentials_and_preserves_existing_bytes(tmp_path):
    populate_examples(tmp_path)
    current = tmp_path / "config/interface.env"
    original = b"INFLUX_TOKEN=fixture-token\r\nINFLUX_ORG=fixture-org\r\nINFLUX_BUCKET=fixture-bucket\r\n"
    current.write_bytes(original)
    init_runtime_config(tmp_path)
    influx = (tmp_path / "config/influx.env").read_text()
    consumers = (tmp_path / "config/consumers.env").read_text()
    assert "DOCKER_INFLUXDB_INIT_ADMIN_TOKEN=fixture-token" in influx
    assert "DOCKER_INFLUXDB_INIT_ORG=fixture-org" in influx
    assert "DOCKER_INFLUXDB_INIT_BUCKET=fixture-bucket" in influx
    assert "INFLUX_TOKEN=fixture-token" in consumers
    assert current.read_bytes() == original
    init_runtime_config(tmp_path)
    assert (tmp_path / "config/influx.env").read_text() == influx
    assert (tmp_path / "config/consumers.env").read_text() == consumers


def test_private_bundle_include_only_runtime_data(tmp_path):
    populate_examples(tmp_path)
    init_runtime_config(tmp_path)
    extra = (
        "outputs/point/run/metadata.json", "outputs/monitor/run/metrics.ndjson",
        "monitor/local_server.py", "monitor/web/app.js", "monitor/state/collector.lock",
        "deploy/.state.json", "deploy/runtime.env", "scripts/.state.json",
        "producer/comtrades/example.dat", "mu320_productor_windows_final.py",
        "sv_consumer_generic.py", "config/producer.env", "config/nodes.env",
        ".aws/credentials", "consumers/configpy.env", "loki/.htpasswd", "diagnostic.csv",
    )
    required = (*RUNTIME_FILES, "signal_processing/harmonics.py", "interface/back/app/services/harmonic_storage.py")
    for path in (*required, *OPTIONAL_AI_FILES, *extra):
        dest = tmp_path / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"fixture\r\n")
    for path in (*required, *OPTIONAL_AI_FILES):
        assert (ROOT / path).is_file(), path

    output = tmp_path / "private.zip"
    build_bundle(tmp_path, output)
    with zipfile.ZipFile(output) as archive:
        names = {name.split("/", 1)[1] for name in archive.namelist()}
        assert set(required) <= names
        assert {name for name in names if name.endswith(".env")} == {"config/" + name for name in CONFIG_FILES}
        assert not set(extra + OPTIONAL_AI_FILES) & names
        assert archive.read(f"{tmp_path.name}/deploy/start-node.sh") == b"fixture\n"


def test_existing_harmonics_api_reads_legacy_and_compact_rms(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "interface/back"))
    from app.services.series_service import SeriesService

    class Influx:
        bucket = "fixture"

        def query_stream(self, flux):
            tags = {"MeasurePoint": "MP", "signal": "voltages", "phase": "A"}
            if '"HarmonicSpectra"' not in flux:
                yield SimpleNamespace(values={**tags, "_time": "2026-01-01T00:00:00Z",
                                              "_field": "amplitude", "_value": 10, "order": "5"})
                return
            assert 'r["MeasurePoint"] == "MP"' in flux
            assert 'r["order"]' not in flux
            good = {"orders": [[1, 100, 1, 100], [5, 7.1, 2, 7.1]], "quality": "valid", "thd_percent": 7.1}
            bad = {"orders": [], "quality": "invalid", "thd_percent": None}
            for index, spectrum in enumerate((good, bad), 1):
                yield SimpleNamespace(values={**tags, "_time": f"2026-01-01T00:00:0{index}Z",
                                              "_value": json.dumps(spectrum)})

    response = SeriesService(Influx(), 5000, 50000, 208).query({
        "measurement": "Harmonics", "start": "2026-01-01T00:00:00Z", "stop": "2026-01-01T00:00:03Z",
        "mode": "raw", "fields": ["amplitude", "THD_percent"], "filters": {"MeasurePoint": "MP", "order": "5"},
    })
    series = {item["field"]: item for item in response["series"]}
    assert all(item["tags"]["order"] == "5" for item in series.values())
    assert series["amplitude"]["values"] == pytest.approx([10 / math.sqrt(2), 7.1])
    assert series["THD_percent"]["values"] == [7.1]
