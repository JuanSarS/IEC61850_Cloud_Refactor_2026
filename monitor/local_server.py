"""Loopback evidence writer and read-only view of the existing NDJSON collector."""
import argparse
import base64
import http.client
import json
import mimetypes
import re
import shutil
import struct
import subprocess
import threading
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "outputs"
CO = timezone(timedelta(hours=-5))
LIMIT = 64 * 1024 * 1024
LOCK = threading.Lock()


def safe_name(value):
    name = re.sub(r'[^a-zA-Z0-9_-]', '_', value)[:80] or 'punto'
    return '_' + name if re.fullmatch(r'CON|PRN|AUX|NUL|(?:LPT|COM)[0-9]', name, re.I) else name


def directory(parent, stamp):
    if parent.resolve() != parent.absolute() or not parent.is_relative_to(OUTPUT):
        raise ValueError("Ruta no admisible")
    parent.mkdir(exist_ok=True, parents=True)
    for i in range(10000):
        path = parent / (stamp if not i else f"{stamp}_{i}")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            continue
    raise ValueError("Demasiadas exportaciones")


def save(data, server, admin):
    meta = data["metadata"]
    raw = json.dumps(meta, ensure_ascii=False, allow_nan=False).encode()
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("JSON demasiado grande")
    images = {}
    for name, encoded in data["images"].items():
        if not re.fullmatch(r'(?:[0-9]{2}_[A-Za-z0-9_-]{1,100}|(?:Calculated|Stored)_Harmonics_(?:Voltage|Current)_Phase_[ABC])\.png', name):
            raise ValueError("Nombre PNG no permitido")
        png = base64.b64decode(encoded, validate=True)
        if (not png.startswith(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR') or len(png) < 57
                or len(png) > 16 * 1024 * 1024 or not png.endswith(b'IEND\xaeB`\x82')
                or not all(0 < n <= 32767 for n in struct.unpack('>II', png[16:24]))):
            raise ValueError("PNG no admisible")
        images[name] = png
    data_files = {}
    if not admin:
        for name, content in data.get("data_files", {}).items():
            if not re.fullmatch(r"(?:Measurements|ClarkeMeasurements|latency|throughput)_AB\.csv|(?:Calculated|Stored)_Harmonics_AB\.json", name):
                raise ValueError("Nombre de datos no permitido")
            if not isinstance(content, str):
                raise ValueError("Contenido de datos no permitido")
            encoded = content.encode("utf-8")
            if len(encoded) > 48 * 1024 * 1024:
                raise ValueError("Archivo de datos demasiado grande")
            data_files[name] = encoded
    date = datetime.fromisoformat(meta["export_utc"].replace("Z", "+00:00"))
    stamp = date.astimezone(CO).strftime("%Y-%m-%d_%H-%M-%S")
    parent = (server.last_session or server.session) / "monitor" if admin else OUTPUT / safe_name(meta["MeasurePoint"])
    folder = directory(parent, stamp)
    try:
        if server.session:
            meta["monitor_history"] = str(server.session.relative_to(OUTPUT) / "metrics.ndjson")
        for name, png in images.items():
            with (folder / name).open("xb") as stream:
                stream.write(png)
        for name, content in data_files.items():
            with (folder / name).open("xb") as stream:
                stream.write(content)
        with (folder / ("panel.json" if admin else "metadata.json")).open("x", encoding="utf8") as stream:
            json.dump(meta, stream, ensure_ascii=False, indent=2)
    except Exception:
        shutil.rmtree(folder)
        raise
    if not admin:
        server.last_session = folder
    return {"folder": str(folder), "count": len(images)}


def latest(path):
    if not path.exists():
        return None
    with path.open('rb') as stream:
        stream.seek(max(0, path.stat().st_size - 2 * 1024 * 1024))
        data = stream.read().split(b'\n')[:-1]
    for line in reversed(data):
        if line.strip():
            return json.loads(line)
    return None


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, mime, code=200):
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def dispatch(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get('Host') != host or (self.command == "POST" and self.headers.get('Origin') != 'http://' + host):
            return self.send_error(403)
        path = self.path.partition('?')[0]
        size = int(self.headers.get('Content-Length', 0))
        if not 0 <= size <= LIMIT:
            return self.send_error(413)
        body = self.rfile.read(size) if size else None
        if self.command == "POST" and path in ('/local/evidence', '/local/panel'):
            with LOCK:
                result = save(json.loads(body), self.server, path.endswith('panel'))
            return self.reply(json.dumps(result).encode(), 'application/json')
        if self.command == 'GET' and path == '/local/metrics':
            result = latest(self.server.session / 'metrics.ndjson')
            return self.reply(json.dumps(dict(record=result, session=str(self.server.session),
                error=self.server.collector.poll() if self.server.collector else None)).encode(), 'application/json')
        if self.command == 'GET' and path == '/local/status':
            return self.reply(json.dumps({"service":"iec61850-lab","root":str(ROOT)}).encode(), 'application/json')
        if path in ('/api/v1/meta/schema', '/api/v1/series/query', '/api/v1/harmonics/calculate', '/api/v1/harmonics/stored'):
            remote = http.client.HTTPConnection(self.server.upstream, timeout=90)
            try:
                remote.request(self.command, self.path, body, {'Content-Type':'application/json'})
                response = remote.getresponse()
                return self.reply(response.read(), 'application/json', response.status)
            finally:
                remote.close()
        if self.command != 'GET':
            return self.send_error(404)
        root = ROOT / 'interface/front'
        if path == '/monitor' or path.startswith('/monitor/'):
            root = ROOT / 'monitor/web'
            path = path.removeprefix('/monitor')
        name = path.strip('/') or 'index.html'
        if not re.fullmatch(r'[\w-]+\.(?:html|js|css)', name) or not (root / name).is_file():
            return self.send_error(404)
        self.reply((root / name).read_bytes(), 'text/javascript' if name.endswith('.js') else mimetypes.guess_type(name)[0])

    def do_GET(self):
        try:
            self.dispatch()
        except (ValueError, KeyError, TypeError, AttributeError, OSError, http.client.HTTPException) as exc:
            self.send_error(400, type(exc).__name__)

    do_POST = do_GET


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--activity', type=int, default=8)
    parser.add_argument('--resume-session', help='Existing local monitor session name')
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    env = (ROOT / 'config/producer.env').read_text(encoding='utf-8-sig')
    url = re.search(r'^UI_PUBLIC_URL=(http://[0-9.]+:8080)\s*$', env, re.M)
    if not url:
        parser.error('Ejecute scripts/status.ps1 para descubrir la interfaz')
    with ThreadingHTTPServer(('127.0.0.1', args.port), Handler) as server:
        # An exclusive Windows file handle also prevents collectors on different ports.
        import msvcrt
        state = ROOT / 'monitor/state'
        state.mkdir(exist_ok=True)
        with (state / 'collector.lock').open('a+b') as lock:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            server.upstream = urlsplit(url[1]).netloc
            server.last_session = None
            if args.resume_session:
                if not re.fullmatch(r'\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d(?:_\d+)?',args.resume_session):
                    parser.error('Invalid local session')
                server.session = OUTPUT / 'monitor' / args.resume_session
                if server.session != server.session.resolve() or not (server.session/'metrics.ndjson').is_file():
                    parser.error('Missing local history')
            else:
                server.session = directory(OUTPUT / 'monitor', datetime.now(CO).strftime('%Y-%m-%d_%H-%M-%S'))
            history = server.session / 'metrics.ndjson'
            stop = state / 'collector.stop'
            stop.unlink(missing_ok=True)
            print(history, flush=True)
            with (state/'collector-errors.log').open('ab') as errors, subprocess.Popen(
                    ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'RemoteSigned', '-File', str(ROOT / 'scripts/loki_monitor.ps1'),
                    '-ExportPath', str(history), '-RefreshSeconds', str(args.activity), '-StopFile', str(stop)], cwd=ROOT,
                    stdout=subprocess.DEVNULL, stderr=errors, creationflags=subprocess.CREATE_NO_WINDOW) as server.collector:
                try:
                    if not args.no_browser:
                        webbrowser.open(f'http://127.0.0.1:{args.port}/monitor')
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    stop.touch()
                    try:
                        server.collector.wait(timeout=100)
                    except subprocess.TimeoutExpired:
                        server.collector.terminate()
                    finally:
                        stop.unlink(missing_ok=True)


if __name__ == '__main__':
    main()

