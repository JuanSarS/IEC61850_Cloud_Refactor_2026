from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _git_bash():
    git = shutil.which("git")
    if os.name == "nt" and git:
        path = Path(git).resolve().parents[1] / "bin/bash.exe"
        if path.is_file():
            return str(path)
    return shutil.which("bash")


def _template():
    class Loader(yaml.SafeLoader):
        pass

    def tag(loader, name, node):
        function = {
            yaml.ScalarNode: loader.construct_scalar,
            yaml.SequenceNode: loader.construct_sequence,
            yaml.MappingNode: loader.construct_mapping,
        }[type(node)]
        return {name: function(node)}

    Loader.add_multi_constructor("!", tag)
    return yaml.load((ROOT / "deploy/aws-ec2-stack.yaml").read_text(encoding="utf-8"), Loader=Loader)


def test_stack_role_capacity_ports_and_startup_signals():
    template = _template()
    resources, parameters = template["Resources"], template["Parameters"]
    active = {key: x for key, x in resources.items() if x["Type"] == "AWS::EC2::Instance" and "Condition" not in x}
    expected = {
        "Kafka": ("m7i-flex.large", 80), "Influx": ("m7i-flex.large", 100),
        "Loki": ("t3.small", 20), "Storage": ("m7i-flex.large", 20),
        "Clarke": ("m7i-flex.large", 20), "Harmonics": ("c7i-flex.large", 20),
        "Interface": ("m7i-flex.large", 20),
    }
    assert set(active) == {role + "Node" for role in expected}
    assert parameters["EnableAI"]["Default"] == "false"
    assert resources["AINode"]["Condition"] == "CreateAI"
    assert parameters["LatestAmiId"]["Default"].endswith("x86_64")
    assert parameters["KafkaRetentionGiB"]["Default"] == 24

    bash = _git_bash()
    for role, (instance_type, disk) in expected.items():
        name = role + "Node"
        resource = active[name]
        props = resource["Properties"]
        assert props["InstanceType"]["Ref"] == role + "InstanceType"
        ebs = props["BlockDeviceMappings"][0]["Ebs"]
        assert ebs["VolumeSize"]["Ref"] == role + "DiskGiB"
        assert ebs["VolumeType"] == "gp3" and ebs["Encrypted"]
        assert parameters[role + "InstanceType"]["Default"] == instance_type
        assert parameters[role + "DiskGiB"]["Default"] == disk
        assert resource["CreationPolicy"]["ResourceSignal"] == {"Count": 1, "Timeout": "PT45M"}
    for name, resource in {**active, "AINode": resources["AINode"]}.items():
        script = resource["Properties"]["UserData"]["Fn::Base64"]["Sub"]
        assert f"--resource '{name}'" in script
        assert "trap finish EXIT" in script and 'cfn-signal --exit-code "$rc"' in script
        assert "deploy/bootstrap-node.sh" in script
        if bash:
            subprocess.run([bash, "-n"], input=script, text=True, check=True, timeout=15)


@pytest.fixture
def shell_node(tmp_path):
    bash = _git_bash()
    if not bash:
        pytest.skip("Bash unavailable")
    for folder in ("deploy", "bin", "config", "monitor/state"):
        (tmp_path / folder).mkdir(parents=True, exist_ok=True)
    for file in ("start-node.sh", "check-node.sh"):
        shutil.copy(ROOT / "deploy" / file, tmp_path / "deploy" / file)
    for file in ("consumers.env", "influx.env", "interface.env"):
        (tmp_path / "config" / file).write_text("# fixture\n")
    (tmp_path / "bin/docker").write_bytes(b"""#!/bin/bash
printf 'docker %s\n' "$*" >> calls.log
case "$*" in
  *StartedAt*) echo "${TEST_STARTED:?}";;
  inspect*) echo "${TEST_RUNNING:-true}";;
  compose*) exit 0;;
  *) exit 9;;
esac
""")
    (tmp_path / "bin/curl").write_bytes(b"""#!/bin/bash
printf 'curl %s\n' "${!#}" >> calls.log
case "${!#}" in
  */api/token) echo fixture-token;;
  */local-ipv4) echo 192.0.2.10;;
  */public-ipv4) echo 192.0.2.11;;
  http://127.0.0.1:8080/) exit 0;;
  */api/v1/health) exit "${TEST_HEALTH:-0}";;
  *) exit 9;;
esac
""")
    (tmp_path / "bin/python3").write_bytes(b'#!/bin/bash\nexec python "$@"\n')

    def run(file, role, mode, **extras):
        return subprocess.run(
            [bash, "-c", 'chmod +x bin/*; export PATH="$PWD/bin:$PATH"; bash "$@"', "test",
             f"deploy/{file}", role, mode],
            cwd=tmp_path, env={**os.environ, **extras}, text=True,
            capture_output=True, timeout=20,
        )
    return tmp_path, run


def test_startup_waits_on_light_interface_readiness(shell_node):
    path, run = shell_node
    success = run("start-node.sh", "interface", "")
    assert success.returncode == 0, success.stderr
    calls = (path / "calls.log").read_text()
    assert "--profile interface up -d --build --force-recreate" in calls
    assert "/api/v1/health" in calls
    assert "/meta/schema" not in calls
    assert calls.index("compose") < calls.index("/api/v1/health")
    failure = run("check-node.sh", "interface", "--startup", TEST_HEALTH="22")
    assert failure.returncode == 3 and "check failed" in failure.stderr


def test_consumer_readiness_requires_fresh_assignment_and_write_marker(shell_node):
    path, run = shell_node
    now = datetime.now(timezone.utc)
    started = (now - timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
    missing = run("check-node.sh", "storage", "--startup", TEST_STARTED=started)
    assert missing.returncode == 3 and "missing/stale" in missing.stderr
    marker = path / "monitor/state/ready.json"
    marker.write_text(json.dumps({"time_utc": (now - timedelta(seconds=20)).isoformat()}))
    stale = run("check-node.sh", "storage", "--startup", TEST_STARTED=started)
    assert stale.returncode == 3
    marker.write_text(json.dumps({"time_utc": datetime.now(timezone.utc).isoformat()}))
    ready = run("check-node.sh", "storage", "--startup", TEST_STARTED=started)
    assert ready.returncode == 0, ready.stderr
