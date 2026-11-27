#!/usr/bin/env bash
set -euo pipefail
cd /opt/iec61850/IEC61850_Cloud_Refactor_2026
set -a; source config/consumers.env; set +a
RESPONSE=$(curl --fail --silent --show-error --get -u "$LOKI_USER:$LOKI_PASSWORD" --data-urlencode 'query={app="iec_observer"}' --data-urlencode 'limit=500' http://127.0.0.1:3101/loki/api/v1/query_range)
printf '%s' "$RESPONSE" | python3 -c '
import sys,json
obj=json.load(sys.stdin)
if obj.get("status")!="success": raise SystemExit("Loki API returned error")
events=[]
for stream in obj.get("data",{}).get("result",[]):
    for ns,line in stream.get("values",[]):
        try: events.append(json.loads(line))
        except Exception: pass
roles=set(x.get("role") for x in events)
components=set(x.get("component") for x in events)
print("Loki observer events:",len(events),"roles:",sorted(str(x) for x in roles),"components:",sorted(str(x) for x in components))
if "producer" not in roles: raise SystemExit("FAIL: producer heartbeat missing from Loki")
if "consumer" not in roles: raise SystemExit("FAIL: consumer observer heartbeat missing from Loki")
print("PASS: Producer + consumer observer events received")
'
