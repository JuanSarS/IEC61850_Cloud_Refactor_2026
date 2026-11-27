"""Load generated, non-secret LOCAL producer settings without extra dependencies."""
from pathlib import Path
import os

def load_producer_env():
    root = Path(__file__).resolve().parents[1]
    path = root / 'config' / 'producer.env'
    if not path.is_file():
        return None
    for raw in path.read_text(encoding='utf-8-sig').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return path
