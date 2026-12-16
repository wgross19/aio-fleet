"""Public CI pulls must not depend on a runner's saved Docker login."""

import json
import os
import stat
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ".github/scripts/public-container-reads.sh"
STEP = "Isolate public container reads from runner credentials"
JOBS = {
    "aio-base": {"build", "rehearse"},
    "app-recovery": {"gbrain"},
    "base-enrollment": {"verify"},
    "base-recovery": {"recover"},
    "baselines": {"baseline"},
    "candidate-rehearsal": {"build", "qualify", "transfer"},
    "channel-audit": {"compare"},
    "ci": {"recovery"},
    "fastcrw-rehearsal": {"rehearse"},
    "fastcrw-upgrade": {"upgrade"},
    "gbrain-arm64-release-qualification": {"qualify"},
    "gbrain-history": {"upgrade"},
    "honcho-arm64-release-qualification": {"qualify"},
    "honcho-baseline": {"observe"},
    "honcho-history": {"upgrade"},
    "migration-replay": {"replay"},
    "promotion-rehearsal": {"loopback"},
    "qualified-build": {"build", "qualify"},
    "schema-replay": {"schema"},
    "settings-replay": {"replay"},
    "smoke-test": {"smoke"},
    "stateful-restore": {"restore"},
}


def test_isolate_only_readers_before_container_operations():
    script = (ROOT / SCRIPT).read_text()
    expected = {(name, job) for name, jobs in JOBS.items() for job in jobs}
    found = set()
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        workflow = yaml.safe_load(path.read_text())
        for name, job in workflow["jobs"].items():
            steps = job.get("steps", [])
            for index, step in enumerate(steps):
                if step.get("name") != STEP:
                    continue
                key = (path.stem, name)
                assert key in expected and key not in found
                found.add(key)
                assert "environment" not in job
                assert set(
                    job.get("permissions", workflow["permissions"]).values()
                ) == {"read"}
                before = steps[:index]
                assert not any(
                    s.get("uses", "").startswith("docker/")
                    or "docker " in s.get("run", "")
                    or "skopeo " in s.get("run", "")
                    for s in before
                )
                checkouts = [
                    s["with"]
                    for s in before
                    if s.get("uses", "").startswith("actions/checkout@")
                ]
                assert checkouts and all(
                    s.get("persist-credentials") is False for s in checkouts
                )
                if "repository" in checkouts[0] or "sparse-checkout" in checkouts[0]:
                    # No Fleet script is available here. Never execute the app's copy.
                    assert step == {
                        "name": STEP,
                        "shell": "bash",
                        "run": script[script.index("set -euo pipefail") :],
                    }
                else:
                    assert step == {"name": STEP, "run": "bash " + SCRIPT}
    assert found == expected


def test_public_clients_get_fresh_empty_auth_files(tmp_path):
    parent = tmp_path / "runner temp"
    parent.mkdir()
    original = tmp_path / "config.json"
    original.write_text("preexisting configuration")
    output = tmp_path / "env"
    observed = set()
    for _ in range(2):
        output.write_text("")
        result = subprocess.run(
            ["bash", str(ROOT / SCRIPT)],
            env={
                "PATH": os.environ["PATH"],
                "RUNNER_TEMP": str(parent),
                "GITHUB_ENV": str(output),
                "DOCKER_CONFIG": str(tmp_path),
                "REGISTRY_AUTH_FILE": str(original),
            },
            capture_output=True,
            check=True,
            timeout=5,
        )
        assert not result.stdout and not result.stderr
        env = dict(line.split("=", 1) for line in output.read_text().splitlines())
        assert set(env) == {"DOCKER_CONFIG", "REGISTRY_AUTH_FILE"}
        folder = Path(env["DOCKER_CONFIG"])
        config = Path(env["REGISTRY_AUTH_FILE"])
        assert folder.parent == parent and folder not in observed
        assert config == folder / "config.json"
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        assert stat.S_IMODE(config.stat().st_mode) == 0o600
        assert json.loads(config.read_text()) == {"auths": {}}
        observed.add(folder)
    assert original.read_text() == "preexisting configuration"
