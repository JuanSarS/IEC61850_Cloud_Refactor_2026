import json
import os
from pathlib import Path
from types import SimpleNamespace
import pytest
from monitor import local_server as lab
import sv_consumer_generic as sv


def test_local_sessions_and_complete_ndjson(tmp_path, monkeypatch):
    monkeypatch.setattr(lab, "OUTPUT", tmp_path)
    service = SimpleNamespace(session=tmp_path/"monitor"/"run", last_session=None)
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j4XkAAAAASUVORK5CYII="
    data = dict(metadata={"MeasurePoint":"../CON","export_utc":"2026-12-01T03:00:00Z"},images={"01_A.png":png})
    folder = Path(lab.save(data, service, False)["folder"])
    assert folder == tmp_path/"___CON"/"2026-11-30_22-00-00"
    next_folder = Path(lab.save(data, service, False)["folder"])
    assert next_folder.name.endswith("_1")
    admin = Path(lab.save(data, service, True)["folder"])
    assert admin.parent == next_folder/"monitor"
    assert (admin/"panel.json").is_file()
    assert lab.safe_name("Lpt1") == "_Lpt1"
    with pytest.raises(ValueError):
        lab.save(dict(data, images={"../escape.png":png}), service, False)
    history = tmp_path/"metrics.ndjson"
    assert lab.latest(history) is None
    record = {"latency":[{"Latency_ms":-2}],"containers":[{"Status":"exited","Restarts":2}]}
    history.write_bytes(json.dumps(record).encode()+b'\n{"broken":')
    assert lab.latest(history) == record


def test_sv_mixed_station_and_sample_times():
    output = sv.KafkaOutput.__new__(sv.KafkaOutput)
    collected = []
    output.include_raw = False
    output.samples_decoded = 0
    output.sv_missing = 0
    output.send = collected.append
    frame = sv._build_test_frame(3, vlan=True).replace(b"TESTMU01", b"OTHER_MU", 1)
    reader = sv.Consumer(profile="9-2le", jsonl=None, appid=0x4000, dst_mac="01:0c:cd:04:00:01",
                         sv_id="TESTMU01", print_first=0, stats_every=100, kafka_output=output)
    reader.handle_bytes(frame, 1800000000.0)
    assert [s["sv_metadata"]["smp_cnt"] for s in collected] == [1,2]
    assert all(s["sv_metadata"]["smp_synch"] == 2 and len(s["voltages"]) == len(s["currents"]) == 3 for s in collected)
    assert collected[0]["timeStamp"] < collected[1]["timeStamp"]
    assert collected[0]["sv_metadata"]["capture_time_utc"] == collected[1]["sv_metadata"]["capture_time_utc"]
    assert all(s["timestamp_origin"].endswith("UNVERIFIED") and not s["timestamp_validated"] for s in collected)


def test_monitor_browser(tmp_path, monkeypatch):
    from threading import Thread
    from datetime import datetime, timezone
    from http.server import ThreadingHTTPServer
    playwright = pytest.importorskip("playwright.sync_api")
    expect = playwright.expect
    browser_path = Path(os.getenv("IEC_UI_BROWSER", "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"))
    if not browser_path.is_file():
        pytest.skip("Configure IEC_UI_BROWSER for the monitor fixture")
    monkeypatch.setattr(lab, "OUTPUT", tmp_path)
    with ThreadingHTTPServer(("127.0.0.1",0), lab.Handler) as server:
        server.session = tmp_path
        server.last_session = server.collector = None
        Thread(target=server.serve_forever,daemon=True).start()
        try:
            with playwright.sync_playwright() as driver:
                browser = driver.chromium.launch(executable_path=str(browser_path),
                                                 headless=True, args=["--disable-gpu"])
                page = browser.new_page()
                calls = []
                page.on("request",lambda req:calls.append(req.url))
                url = f"http://127.0.0.1:{server.server_port}"
                page.goto(url+"/monitor")
                expect(page.locator("#panel")).to_contain_text("NO DATA")
                page.locator("#pause").click()
                record = {"time_utc":datetime.now(timezone.utc).isoformat(),"stack":"fixture",
                          "activity":[{"Component":"producer","Status":"ACTIVE","Age_s":42}],
                          "latency":[{"Latency_ms":-7.25,"Status":"ACTIVE","Age_s":2}],
                          "containers":[{"Name":"stopped-fixture","Status":"exited","Restarts":3}],
                          "errors":["fixture error"]}
                (tmp_path/"metrics.ndjson").write_text(json.dumps(record)+"\n",encoding="utf8")
                count = len(calls)
                page.wait_for_timeout(3100)
                assert count == len(calls)
                page.locator("#refresh").click()
                for label in ["STALE","-7.25","exited","ERROR"]:
                    expect(page.locator("#panel")).to_contain_text(label)
                page.locator("#save").click()
                expect(page.locator("#message")).to_contain_text(str(tmp_path))
                panel = next(tmp_path.rglob("panel.json"))
                assert json.loads(panel.read_text("utf8"))["record"] == record
                assert (panel.parent/"01_Monitor.png").stat().st_size>1000
                page.locator("#pause").click()
                record["stack"]="periodic"
                with (tmp_path/"metrics.ndjson").open("a",encoding="utf8") as output:
                    output.write(json.dumps(record)+"\n")
                expect(page.locator("#panel")).to_contain_text("periodic",timeout=6000)
                assert all(call.startswith(url+"/") for call in calls)
                assert page.request.post(url+"/local/panel",headers={"Origin":"http://other.invalid"},data={}).status==403
                browser.close()
        finally:
            server.shutdown()


def test_failed_delivery_is_reported_at_shutdown():
    output = sv.KafkaOutput.__new__(sv.KafkaOutput)
    output.delivery_errors = output.samples_delivery_failed = output.samples_acked = 0
    output._delivery("fixture timeout", None, 7)
    assert output.samples_delivery_failed == 7 and output.samples_acked == 0
    output.batch = SimpleNamespace(flush=lambda: None)
    output.producer = SimpleNamespace(flush=lambda timeout: 0)
    output._heartbeat = lambda **kwargs: None
    with pytest.raises(RuntimeError, match="delivery_errors=1"):
        output.close()


def test_local_proxy_and_capture(tmp_path, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from http.client import HTTPConnection
    from threading import Thread
    class FixtureAPI(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert self.path == "/api/v1/series/query" and payload == {"measurement":"Measurements"}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"points":0}')
    monkeypatch.setattr(lab, "OUTPUT", tmp_path)
    with ThreadingHTTPServer(("127.0.0.1",0),FixtureAPI) as api, ThreadingHTTPServer(("127.0.0.1",0),lab.Handler) as server:
        server.session,server.last_session=tmp_path/"monitor"/"run",None
        server.upstream=f"127.0.0.1:{api.server_port}"
        for instance in (api,server):
            Thread(target=instance.serve_forever,daemon=True).start()
        client=HTTPConnection("127.0.0.1",server.server_port,timeout=3)
        headers={"Origin":f"http://127.0.0.1:{server.server_port}","Content-Type":"application/json"}
        try:
            client.request("POST","/api/v1/series/query",json.dumps({"measurement":"Measurements"}),headers)
            assert json.load(client.getresponse()) == {"points":0}
            payload={"metadata":{"MeasurePoint":"SV1","export_utc":"2026-01-01T05:00:00Z"},"images":{}}
            client.request("POST","/local/evidence",json.dumps(payload),headers)
            output=json.load(client.getresponse())
            assert Path(output["folder"]) == tmp_path/"SV1"/"2026-01-01_00-00-00"
            client.request("GET","/../config/producer.env")
            assert client.getresponse().status==404
        finally:
            client.close()
            server.shutdown()
            api.shutdown()

