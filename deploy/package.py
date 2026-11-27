#!/usr/bin/env python3
"""Make a PRIVATE EC2 bundle with ONLY cloud services (never a LOCAL producer)."""
from pathlib import Path
import zipfile, sys
root = Path(__file__).resolve().parents[1]
for name in ['influx.env', 'consumers.env', 'interface.env']:
    p = root/'config'/name
    if not p.is_file() or not p.read_text().strip():
        sys.exit('Run deploy/deploy.ps1 to generate config/'+name)
out = root.parent/(root.name+'-private.zip')
with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
    for p in sorted(root.rglob('*')):
        if not p.is_file():continue
        rel = p.relative_to(root)
        if ('__pycache__' in rel.parts or '.git' in rel.parts or 'state' in rel.parts or '.venv' in rel.parts or '.pytest_cache' in rel.parts or '.mypy_cache' in rel.parts or
            rel.parts[0] in ('producer','tests') or
            rel.as_posix() in ('sv_consumer_generic.py','config/producer.env','loki/.htpasswd','deploy/.state.json') or
            rel.suffix in ('.pyc','.log','.zip') or rel.name.endswith('-private.zip')):
            continue
        archive.write(p,arcname=str(Path(root.name)/rel))
print(f'PRIVATE EC2-only bundle: {out}')
