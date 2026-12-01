import json
import math
import mimetypes
import os
from pathlib import Path
import time

import pytest

playwright = pytest.importorskip("playwright.sync_api")
ROOT = Path(__file__).resolve().parents[1]
FRONT = ROOT / "interface/front"
MP = "MOCK_GE_MU_4800"
EDGE = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")


def _catalog():
    fields = {
        "Measurements": ["V_PhaseA", "V_PhaseB", "V_PhaseC", "I_PhaseA", "I_PhaseB", "I_PhaseC"],
        "ClarkeMeasurements": ["alpha_v", "beta_v", "zero_v", "alpha_i", "beta_i", "zero_i"],
        "latency": ["latency_ms"],
        "throughput": ["samples_per_sec", "messages_per_sec"],
    }
    return {"measurements": {
        name: {"expected_fields": available, "expected_tags": ["MeasurePoint"] if name not in {"latency","throughput"} else ["consumer"],
               "discovered_tag_values": {"MeasurePoint": [MP]},
               "default_view": {"default_fields": available}}
        for name, available in fields.items()
    }}


def _wave(payload, epoch):
    timestamps = [epoch + round(i * 1e6 / 4800) for i in range(1200)]
    series = []
    for index, field in enumerate(payload["fields"]):
        voltage = field.endswith("_v") or field.startswith("V_")
        amplitude = 120 if voltage else 5
        theta = (-2 * math.pi / 3) * (index % 3)
        if field.startswith("beta"):
            theta = math.pi / 2
        elif field.startswith("alpha"):
            theta = 0
        values = [amplitude * (math.sin(i * math.pi / 40 + theta) + .12 * math.sin(5 * i * math.pi / 40))
                  if not field.startswith("zero") else .5 * math.sin(i * math.pi / 40) for i in range(1200)]
        series.append(dict(field=field, tags={"MeasurePoint": MP}, unit="V" if voltage else "A",
                           epoch_us=timestamps, epoch_sub_us_ns=[0 if i % 3 == 0 else 311 for i in range(1200)],
                           values=values, cadence={"median_interval_us": 208.333, "gaps_gt_1_5_nominal": 0}))
    return dict(measurement=payload["measurement"], series=series, series_count=len(series),
                points=len(series)*len(timestamps), aggregate={"waveform_exact": True, "applied": False},
                window={"origin_epoch_us": epoch, "start_epoch_us": epoch, "end_epoch_us": timestamps[-1]+208},
                stats={"query_ms": 4, "response_kb": 110})


def _spectrum(start, end):
    return {
        "status": "ok", "measure_point": MP,
        "window": {"start_ns": str(start), "end_ns": str(end), "f0_hz": 60, "observed_f0_hz": 60.03,
                   "sampling_hz": 4800, "received_samples": 960, "expected_samples": 960,
                   "coverage": 1, "quality": "valid", "method": "fft"},
        "channels": [{
            "phase": phase, "signal": signal, "unit": "V" if signal == "voltages" else "A",
            "thd_percent": 11.18,
            "orders": [[1, 84, -90, 100], [2, 0.12, 5, .14], [3, .05, 3, .06],
                       [4, .02, 4, .02], [5, 8.4, -70, 10], [6, 0.05, 2, .06], [7, 4.2, -40, 5]],
        } for signal in ("voltages", "currents") for phase in "ABC"]
    }


def test_responsive_interface_cursors_clarke_and_both_harmonic_views(tmp_path, monkeypatch):
    executable = os.getenv("IEC_UI_BROWSER", str(EDGE))
    assets = Path(os.getenv("IEC_UI_TEST_ASSETS", ROOT / ".venv/ui-test"))
    if not Path(executable).is_file() or not (assets / "uPlot.esm.js").is_file():
        pytest.skip("Configure IEC_UI_BROWSER and IEC_UI_TEST_ASSETS for the browser fixture")
    evidence = os.getenv("IEC_UI_EVIDENCE")
    if evidence:
        evidence = Path(evidence)
        evidence.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("TMP", str(tmp_path))
    epoch = time.time_ns() // 1000 - 400_000
    request_log = []
    errors = []
    missing = set()

    def serve(route):
        from urllib.parse import urlsplit

        url = urlsplit(route.request.url)
        path = url.path
        if url.hostname == "cdn.jsdelivr.net":
            name = path.split("/")[-1]
            route.fulfill(path=str(assets / name), content_type="text/css" if name.endswith(".css") else "text/javascript",
                          headers={"Access-Control-Allow-Origin": "*"})
            return
        if path.startswith("/api/v1/meta/"):
            route.fulfill(json=_catalog())
        elif path == "/api/v1/series/query":
            payload = route.request.post_data_json
            request_log.append(("series", payload))
            result = _wave(payload, epoch)
            if payload["measurement"] in missing:
                result.update(series=[], points=0, series_count=0)
            if payload["measurement"] in ("latency","throughput"):
                for series in result["series"]:
                    series.update(tags={"consumer":"storage"}, unit={"latency_ms":"ms","samples_per_sec":"muestras/s","messages_per_sec":"mensajes/s"}[series["field"]])
            route.fulfill(json=result)
        elif path == "/api/v1/harmonics/calculate":
            payload = route.request.post_data_json
            request_log.append(("calculate", payload))
            route.fulfill(json=_spectrum(payload["start_ns"], payload["end_ns"]))
        elif path == "/api/v1/harmonics/stored":
            payload = route.request.post_data_json
            request_log.append(("stored", payload))
            if sum(kind == "stored" for kind, _ in request_log) == 2:
                route.fulfill(json={"status": "no_data", "measure_point": MP})
            elif payload.get("scope") == "historical":
                from signal_processing.timestamps import timestamp_ns
                stamp = timestamp_ns(payload["timestamp_ns"])
                route.fulfill(json=_spectrum(stamp - 100_000_000, stamp + 100_000_000))
            else:
                route.fulfill(json=_spectrum(epoch * 1000 - 300_000_000, epoch * 1000 - 100_000_000))
        else:
            local = FRONT / (path.lstrip("/") or "index.html")
            if local.is_file():
                extension = local.suffix
                content_type = "text/javascript" if extension == ".js" else mimetypes.guess_type(local)[0]
                route.fulfill(path=str(local), content_type=content_type)
            else:
                route.fulfill(status=404)

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=executable, headless=True,
                                    args=["--disable-gpu", "--no-sandbox"])
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.route("**/*", serve)
        page.goto("http://lab.local/", wait_until="domcontentloaded")
        page.locator(".u-over").first.wait_for()
        assert "UTC" in page.locator("#selectionText").inner_text()
        page.select_option("#autoRefresh", "off")
        page.locator('[data-cycles="6"]').click()
        assert "6.00" in page.locator("#selectionText").inner_text()

        before = page.locator("#selectionText").inner_text()
        page.select_option("#activeCursor", "1")
        page.locator(".u-over").first.click(position={"x": 750, "y": 60})
        assert page.locator("#selectionText").inner_text() != before
        page.locator('[data-cycles="12"]').click()
        assert "12.00" in page.locator("#selectionText").inner_text()
        page.locator("#unlockCursor").click()
        assert page.locator("#unlockCursor").get_attribute("aria-pressed") == "true"
        pinned = page.locator("#selectionText").inner_text()
        page.locator(".u-over").first.click(position={"x": 300, "y": 70})
        assert page.locator("#selectionText").inner_text() == pinned

        page.select_option("#measurement", "ClarkeMeasurements")
        page.locator("#loadNow").click()
        page.locator(".clarke-canvas").nth(1).wait_for(timeout=10000)
        assert page.locator(".clarke-canvas").count() == 2
        planes = page.locator(".plane-card .plane-meta")
        assert all("1:1 scale" in planes.nth(i).inner_text() for i in range(2))
        assert all(chr(0xB7) in planes.nth(i).inner_text() for i in range(2))
        assert "A" in planes.nth(1).inner_text()
        page.select_option("#clarkeView", "all")
        assert "Visible interval" in planes.first.inner_text()
        assert "1200" in planes.first.inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        if evidence:
            page.screenshot(path=str(evidence / "clarke-desktop.png"), full_page=True, animations="disabled")

        page.locator('[data-view="calculated"]').click()
        page.locator('[data-cycles="2"]').click()
        assert not any(kind == "calculate" for kind, _ in request_log)
        page.locator("#harmonicRun").click()
        page.get_by_text("THD 11.180%", exact=False).wait_for()
        calculation = next(payload for kind, payload in request_log if kind == "calculate")
        assert int(calculation["end_ns"]) - int(calculation["start_ns"]) > 30_000_000
        page.check("#hideFundamental")
        assert page.get_by_text("H1", exact=True).count() == 0
        page.select_option("#harmonicSignal", "currents")
        page.select_option("#harmonicPhase", "C")
        assert "Current C" in page.locator("#harmonicResult").inner_text()
        page.select_option("#harmonicScale", "percent")
        assert "%" in page.locator(".harmonic-axis").get_attribute("aria-label")
        assert sum(kind == "calculate" for kind, _ in request_log) == 1

        page.locator('[data-view="stored"]').click()
        page.get_by_text("Espectro recuperado.", exact=True).wait_for()
        page.locator("#harmonicRun").click()
        page.get_by_text("Sin espectro completo nuevo. Se conserva el último.", exact=True).wait_for()
        assert "Spectrum age" in page.locator("#harmonicResult").inner_text()
        page.select_option("#storedScope", "selection")
        page.locator("#harmonicRun").click()
        assert request_log[-1][1]["scope"] == "selection"
        page.select_option("#storedScope", "historical")
        page.locator("#harmonicHistory").fill("2026-11-27T10:30:00.120")
        page.locator("#harmonicRun").click()
        page.get_by_text("Espectro recuperado.", exact=True).wait_for()
        from signal_processing.timestamps import timestamp_ns
        assert timestamp_ns(request_log[-1][1]["timestamp_ns"]) == timestamp_ns("2026-11-27T10:30:00.120-05:00")
        import zipfile
        with page.expect_download(timeout=45000) as download:
            page.locator("#saveEvidence").click()
        with zipfile.ZipFile(download.value.path()) as archive:
            assert archive.testzip() is None
            manifest = json.loads(archive.read(next(n for n in archive.namelist() if n.endswith("/metadata.json"))))
            assert manifest["MeasurePoint"] == MP
            assert {f"{kind}_Harmonics_{signal}_Phase_{phase}.png" for kind in ("Stored","Calculated")
                    for signal in ("Voltage","Current") for phase in "ABC"} <= set(manifest["images"])
            assert manifest["spectra"]["stored"]["interval"]["end"]["colombia"].endswith("-05:00")
            clock = page.evaluate("""async () => (await import('/selection.js')).bogotaTimestamp(
                Date.parse('2026-12-02T02:00:00Z')*1000+123,456)""")
            assert clock == "2026-12-01 21:00:00.000123456"
            assert manifest["cursors"]["start_ns"] == calculation["start_ns"]
            assert manifest["spectra"]["stored"]["window"] != manifest["spectra"]["calculated"]["window"]
            assert len(manifest["images"]) == 21, manifest
            assert not manifest["omitted"]
            import struct
            for filename in archive.namelist():
                if filename.endswith(".png"):
                    assert struct.unpack(">I",archive.read(filename)[16:20])[0] == 2100
            import base64
            # Cursor B uses a different orange from phase B. Both cursors must
            # survive composition, along with the plotted trace and axis labels.
            wave_name = next(n for n in archive.namelist() if "Voltage" in n and "plane" not in n)
            if evidence:
                (evidence / "export-wave.png").write_bytes(archive.read(wave_name))
            colors = page.evaluate("""async encoded => {
                const im = new Image(); im.src = 'data:image/png;base64,' + encoded;
                await im.decode();
                const ctx = new OffscreenCanvas(im.width, im.height).getContext('2d');
                ctx.drawImage(im,0,0);
                const pixels = ctx.getImageData(0,0,im.width,im.height).data;
                const hits = [0,0];
                const orangeColumns = new Uint32Array(im.width);
                for(let i=0;i<pixels.length;i+=4) {
                    if (pixels[i]===11 && pixels[i+1]===106 && pixels[i+2]===162) hits[0]++;
                    const x = (i/4) % im.width;
                    if (x > .90*im.width && pixels[i]>pixels[i+1]+50 && pixels[i+1]>pixels[i+2]+34)
                        orangeColumns[x]++;
                }
                hits[1] = Math.max(...orangeColumns);
                return hits;
            }""",base64.b64encode(archive.read(wave_name)).decode())
            assert colors[0] > 0 and colors[1] > 150
        missing.add("throughput")
        with page.expect_download(timeout=45000) as partial:
            page.locator("#saveEvidence").click()
        with zipfile.ZipFile(partial.value.path()) as archive:
            manifest = json.loads(archive.read(next(n for n in archive.namelist() if n.endswith("/metadata.json"))))
            assert {row["chart"] for row in manifest["omitted"]} == {"throughput"}
        assert "Exportación parcial" in page.locator("#evidenceStatus").inner_text()
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        if evidence:
            page.screenshot(path=str(evidence / "harmonics-mobile.png"), full_page=True, animations="disabled")
        page.locator('[data-view="wave"]').click()
        page.locator(".u-over").first.wait_for()
        page.select_option("#measurePoint", MP)
        page.locator('[data-cycles="6"]').click()
        with page.expect_download(timeout=45000):
            page.locator("#saveEvidence").click()
        calculations = [payload for kind,payload in request_log if kind == "calculate"]
        assert len(calculations) == 2 and calculations[-1]["start_ns"] != calculation["start_ns"]
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        assert not errors
        browser.close()
