"""Kafka -> private Loki observer relay for LOCAL producer heartbeat events.

Only telemetry records are consumed; original waveforms are not duplicated or parsed.
"""
import json
import os
import time
from datetime import datetime, timezone
from confluent_kafka import Consumer
from loki_client import push_loki

kafka = os.getenv('KAFKA_BOOTSTRAP','kafka:9092')
topic = os.getenv('OBSERVER_TOPIC', 'iec-observer')
url = os.environ['LOKI_URL']
user = os.getenv('LOKI_USER','')
password = os.getenv('LOKI_PASSWORD','')
consumer = Consumer({'bootstrap.servers': kafka, 'group.id':'iec-observer-hub',
                     'auto.offset.reset':'latest', 'enable.auto.commit':True})
consumer.subscribe([topic])
last = {}
print(f'[OBSERVER HUB] Kafka={kafka} topic={topic} -> Loki (private)',flush=True)
try:
    while True:
        msg = consumer.poll(1.0)
        if msg and not msg.error():
            try:
                item = json.loads(msg.value())
                if item.get('schema') == 'iec.activity.v1' and item.get('role') == 'producer':
                    name = item['component']
                    last[name] = {'last':time.monotonic(),'mode':item.get('mode','unknown'),
                                  'active':bool(item.get('active'))}
                    push_loki(url,user,password,item)
                    print(f'[OBSERVER HUB] {name} active={item.get("active")} samples/s={item.get("samples_per_s")}',flush=True)
            except Exception as exc:
                print(f'[OBSERVER HUB WARNING] relay error: {exc}',flush=True)
        for name, state in list(last.items()):
            if state['active'] and time.monotonic()-state['last']>10:
                item={'schema':'iec.activity.v1','role':'producer','component':name,
                      'mode':state['mode'],'active':False,'samples_per_s':0,
                      'kafka_messages_per_s':0,'reason':'producer_heartbeat_timeout',
                      'time_utc':datetime.now(timezone.utc).isoformat()}
                try:
                    push_loki(url,user,password,item)
                    state['active'] = False
                except Exception as exc:
                    print(f'[OBSERVER HUB WARNING] timeout report: {exc}',flush=True)
finally:
    consumer.close()
