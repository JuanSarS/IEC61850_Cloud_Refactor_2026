#!/usr/bin/env python3
"""Build the private EC2 bundle from an explicit allowlist of runtime files."""
import argparse
from pathlib import Path
import secrets
import zipfile


ROOT = Path(__file__).resolve().parents[1]
CONFIG_FILES = ('influx.env', 'consumers.env', 'interface.env')
RUNTIME_FILES = (
    'deploy/compose.aws.yml', 'deploy/bootstrap-node.sh', 'deploy/start-node.sh', 'deploy/check-node.sh',
    'deploy/check-ingestion.sh', 'deploy/check-loki.sh', 'kafka/zoo.cfg',
    'kafka/kafka-entrypoint.sh', 'influx/Dockerfile', 'influx/entrypoint.sh',
    'loki/nginx.conf', 'monitor/Dockerfile.hub', 'monitor/hub.py',
    'monitor/loki_client.py', 'monitor/sidecar.py', 'monitor/node_probe.py', 'consumers/Dockerfile',
    'consumers/Dockerfile.harmonics', 'consumers/requirements.txt',
    'consumers/Dockerfile.dockerignore', 'consumers/Dockerfile.harmonics.dockerignore',
    'consumers/common.py', 'consumers/consumer_metrics.py',
    'consumers/consumer_storage.py', 'consumers/harmonic_calc.py',
    'interface/back/Dockerfile', 'interface/back/Dockerfile.dockerignore', 'interface/back/requirements.txt',
    'interface/back/run.py', 'interface/front/Dockerfile.aws',
    'interface/front/nginx-interface.conf', 'interface/front/run-front.sh',
)
OPTIONAL_AI_FILES = (
    'consumers/Dockerfile.AI', 'consumers/Dockerfile.AI.dockerignore', 'consumers/requirements_ai.txt',
    'consumers/consumer_IA.py', 'consumers/harmonics_clarke_CNN_LSTM.h5',
)



def init_runtime_config(root: Path) -> None:
    """Initialize missing service files, reusing existing InfluxDB settings."""
    config = root / 'config'
    paths = {name: config / name for name in CONFIG_FILES}
    shared = {
        'TOKEN': ('DOCKER_INFLUXDB_INIT_ADMIN_TOKEN', 'INFLUX_TOKEN'),
        'ORG': ('DOCKER_INFLUXDB_INIT_ORG', 'INFLUX_ORG'),
        'BUCKET': ('DOCKER_INFLUXDB_INIT_BUCKET', 'INFLUX_BUCKET'),
    }
    missing = [name for name, path in paths.items() if not path.exists()]
    if not missing:
        return
    settings = {}
    for name, path in paths.items():
        if name in missing:
            continue
        values = dict(line.split('=', 1) for line in path.read_text(encoding='utf-8-sig').splitlines()
                      if '=' in line and not line.lstrip().startswith('#'))
        for key, aliases in shared.items():
            variable = aliases[0 if name == 'influx.env' else 1]
            entry = values.get(variable, '').strip()
            if not entry:
                raise ValueError(f'Existing config/{name} has no {variable}')
            if settings.setdefault(key, entry) != entry:
                raise ValueError(f'Existing runtime files disagree on InfluxDB {key.lower()}')
    if not settings:
        settings = {'TOKEN': secrets.token_hex(32), 'ORG': 'research', 'BUCKET': 'metrics'}
    for name in missing:
        template = config / (name + '.example')
        values = {aliases[0 if name == 'influx.env' else 1]: settings[key] for key, aliases in shared.items()}
        if name == 'influx.env':
            values['DOCKER_INFLUXDB_INIT_PASSWORD'] = secrets.token_hex(24)
        elif name == 'consumers.env':
            values['LOKI_PASSWORD'] = secrets.token_hex(24)
        lines = []
        for line in template.read_text(encoding='utf-8').splitlines():
            key = line.partition('=')[0]
            lines.append(f'{key}={values[key]}' if key in values else line)
        # Exclusive creation also protects a file created by another process.
        with paths[name].open('x', encoding='utf-8', newline='\n') as file:
            file.write('\n'.join(lines) + '\n')


def build_bundle(root: Path, output: Path, *, include_ai: bool = False, archive_root: str | None = None) -> None:
    files = [root / name for name in RUNTIME_FILES]
    for name in CONFIG_FILES:
        path = root / 'config' / name
        if not path.is_file() or not path.read_bytes().strip():
            raise ValueError(f'Missing runtime configuration: config/{name}')
        files.append(path)
    if include_ai:
        files.extend(root / name for name in OPTIONAL_AI_FILES)
    files.extend((root / 'interface/back/app').rglob('*.py'))
    files.extend((root / 'signal_processing').glob('*.py'))
    for pattern in ('*.html', '*.css', '*.js'):
        files.extend((root / 'interface/front').glob(pattern))
    for path in files:
        if path.relative_to(root).parts[0] == 'outputs' or path.suffix.lower() in {'.ndjson', '.pcap', '.pcapng', '.evidence-tmp'}:
            raise ValueError('Laboratory evidence is local only')
        if path.is_symlink() or path.resolve() != path.absolute() or not path.is_file():
            raise ValueError(f'Invalid runtime file: {path.relative_to(root)}')
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(files):
            name = f'{archive_root or root.name}/{path.relative_to(root).as_posix()}'
            if path.suffix == '.sh':
                archive.writestr(name, path.read_bytes().replace(b"\r\n", b"\n"))
            else:
                archive.write(path, name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / f'{ROOT.name}-private.zip')
    parser.add_argument('--include-ai', action='store_true')
    parser.add_argument('--init-config', action='store_true', help='Create missing service .env files')
    args = parser.parse_args()
    try:
        if args.init_config:
            init_runtime_config(ROOT)
        build_bundle(ROOT, args.output, include_ai=args.include_ai, archive_root='IEC61850_Cloud_Refactor_2026')
    except (OSError, ValueError) as exc:
        parser.exit(1, f'{exc}\n')
    print(f'PRIVATE EC2-only bundle: {args.output}')


if __name__ == '__main__':
    main()
