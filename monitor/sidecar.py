"""Out-of-process consumer observer, reading 1 JSON snapshot/s, NOT every sample."""
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from loki_client import push_loki

source = Path(os.getenv('OBSERVER_METRICS_FILE', '/iec-metrics/current.json'))
role = os.getenv('OBSERVER_ROLE', 'consumer')
url = os.environ['LOKI_URL']
user = os.getenv('LOKI_USER', '')
password = os.getenv('LOKI_PASSWORD', '')
interval = float(os.getenv('OBSERVER_INTERVAL_SEC', '2'))
print(f'[OBSERVER] role={role} snapshot={source} every={interval}s', flush=True)
while True:
    try:
        data = json.loads(source.read_text(encoding='utf-8')) if source.is_file() else {}
        ts = data.get('time_utc')
        age = (datetime.now(timezone.utc)-datetime.fromisoformat(ts)).total_seconds() if ts else float('inf')
        alive = 0 <= age < 6
        if not alive:
            data = {'schema':'iec.activity.v1','role':'consumer','component':role,
                    'active':False,'samples_per_s':0,'kafka_messages_per_s':0,
                    'time_utc':datetime.now(timezone.utc).isoformat(), 'reason':'snapshot_stale_or_absent'}
        else:
            data['active'] = True
        push_loki(url,user,password,data)
        print(f'[OBSERVER] {role} active={data["active"]} samples/s={data.get("samples_per_s",0)}', flush=True)
    except Exception as exc:
        print(f'[OBSERVER WARNING] {role}: {exc}', flush=True)
    time.sleep(interval)
