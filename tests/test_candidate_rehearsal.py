import hashlib
import json
import re
from pathlib import Path

import pytest
import yaml

from aio_fleet import candidate_rehearsal as c


def test_separate_read_only_runners():
    workflow = (
        Path(__file__).parents[1] / ".github/workflows/candidate-rehearsal.yml"
    ).read_text()
    spec = yaml.safe_load(workflow)
    assert spec["permissions"] == {"contents": "read"}
    assert not any(
        v in workflow
        for v in ("secrets.", "--push", "login-action", "environment:", "packages:")
    )
    jobs = spec["jobs"]
    assert jobs["qualify"]["needs"] == ["plan", "build"]
    for job in jobs.values():
        assert "permissions" not in job
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch("[^@]+@[0-9a-f]{40}", step["uses"])
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False
    assert "buildx build" not in str(jobs["qualify"])
    assert "repository:" not in str(jobs["qualify"])
    assert str(jobs["build"]).count("buildx build") == 1
    assert (
        jobs["build"]["steps"][-1]["with"]["name"]
        == jobs["qualify"]["steps"][3]["with"]["name"]
    )
    assert {row["app"] + "/" + row["arch"] for row in c.matrix()["include"]} == {
        "honcho-aio/amd64",
        "honcho-aio/arm64",
        "gbrain-aio/amd64",
        "gbrain-aio/arm64",
        "fastcrw-aio/amd64",
    }


@pytest.mark.parametrize(
    "fault", ["arch", "source", "config", "run", "duplicate", None]
)
def test_observations(monkeypatch, fault):
    app = "fastcrw-aio"
    revision = c.FIXTURES[app][0]
    index, child, config = ["sha256:" + x * 64 for x in "abc"]
    records = [
        {"digest": child, "platform": {"os": "linux", "architecture": "amd64"}},
        {"platform": {"os": "unknown", "architecture": "unknown"}},
    ]
    if fault == "duplicate":
        records.append(records[0])
    objects = {
        index: {"manifests": records},
        child: {"config": {"digest": config}},
        config: {
            "architecture": "arm64" if fault == "config" else "amd64",
            "os": "linux",
        },
    }
    monkeypatch.setattr(
        c, "read", lambda kind, digest: json.dumps(objects[digest]).encode()
    )

    def evidence(name, sha, pin, platforms, reader):
        assert (name, sha, pin) == (app, revision, index)
        assert platforms == {"linux/amd64": child} and reader is c.read
        return {"linux/amd64": {"subject": child, "fleet_run": "10"}}

    monkeypatch.setattr(c, "statement_set", evidence)

    def call():
        return c.inspect_candidate(
            app,
            "a" * 40 if fault == "source" else revision,
            "arm64" if fault == "arch" else "amd64",
            index,
            "42" if fault == "run" else "10",
        )

    if fault:
        with pytest.raises(c.Hold):
            call()
    else:
        assert call()["config"] == config and call()["subject"] == child


@pytest.mark.parametrize("fault", ["host", "architecture", "checksum", "config", None])
def test_no_rebuild(monkeypatch, tmp_path, fault):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "candidate"
    root.mkdir()
    index = "sha256:" + "a" * 64
    (root / "image.tar").write_bytes(b"image")
    (root / "index").write_text(index)
    (root / "checksum").write_text(
        hashlib.sha256(b"changed" if fault == "checksum" else b"image").hexdigest()
    )
    for key, val in {
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_TEMP": str(tmp_path),
        "APP": "honcho-aio",
        "APP_SHA": "abc",
        "ARCH": "amd64",
        "GITHUB_SHA": "abc",
        "GITHUB_RUN_ID": "31",
        "GITHUB_RUN_ATTEMPT": "1",
        "DOCKER_HOST": "remote" if fault == "host" else "",
    }.items():
        monkeypatch.setenv(key, val)
    monkeypatch.setattr(
        c.platform,
        "machine",
        lambda: "aarch64" if fault == "architecture" else "x86_64",
    )
    monkeypatch.setattr(
        c, "inspect_candidate", lambda *a: {"subject": index, "config": "cfg"}
    )
    calls = []

    def docker(*args, **kw):
        calls.append(args)
        return "bad" if fault == "config" else "cfg"

    monkeypatch.setattr(c, "docker", docker)
    monkeypatch.setattr(
        c.subprocess, "run", lambda args, **kw: calls.append(tuple(args))
    )
    if fault:
        with pytest.raises(c.Hold):
            c.rehearse()
        assert not Path("candidate.json").exists()
        assert not any(item[0] == "tag" for item in calls)
    else:
        c.rehearse()
        assert [cmd[0] for cmd in calls] == ["/usr/bin/skopeo", "pull", "image", "tag"]
        assert calls[1][1] == c.LOCAL + "@" + index and calls[-1][1] == "cfg"


def test_restore_uses_verified_image_before_observation():
    workflow = Path(".github/workflows/candidate-rehearsal.yml").read_text()
    steps = yaml.safe_load(workflow)["jobs"]["qualify"]["steps"]
    verify, history, restore, upload = steps[-4:]
    assert "candidate_rehearsal verify" in verify["run"]
    assert (
        "gbrain-history.sh" in history["run"] and "honcho-history.py" in history["run"]
    )
    assert "if" not in restore and "continue-on-error" not in restore
    assert "if" not in upload and "upload-artifact@" in upload["uses"]
    assert restore["env"] == {"APP": "${{ matrix.app }}", "ARCH": "${{ matrix.arch }}"}
    script = restore["run"]
    assert "set -euo pipefail" in script and "gbrain-aio|honcho-aio)" in script
    assert "candidate.json" in script and "select(.app == $app and .platform" in script
    assert 'docker tag "$config" restore:local' in script
    assert script.strip().endswith("python3 infra/runtime/stateful.py")
    assert "docker pull" not in script and "docker build" not in script
    assert "infra/runtime/fixture_provider.py" in workflow
