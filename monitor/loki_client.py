"""Tiny Loki HTTP push client using only the Python standard library."""
import base64
import json
import time
import urllib.request
import urllib.error


def push_loki(url, username, password, data):
    payload = {
        'streams': [{
            'stream': {'app': 'iec_observer', 'role': str(data.get('role','unknown')),
                       'component': str(data.get('component', 'unknown'))},
            'values': [[str(time.time_ns()), json.dumps(data, separators=(',',':'))]],
        }]
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), method='POST',
                                 headers={'Content-Type':'application/json'})
    if username and password:
        token = base64.b64encode(f'{username}:{password}'.encode()).decode()
        req.add_header('Authorization', f'Basic {token}')
    with urllib.request.urlopen(req, timeout=5) as response:
        if response.status not in (200, 204):
            raise RuntimeError(f'Loki HTTP {response.status}')
