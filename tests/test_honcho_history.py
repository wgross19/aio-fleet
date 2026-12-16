"""A known ARM64 startup failure must never count as a working upgrade."""

import importlib.util
import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def history():
    spec = importlib.util.spec_from_file_location(
        "honcho_history", Path("infra/runtime/honcho-history.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_full_versions_and_distinct_native_manifests(history):
    assert set(history.IMAGES) == {"amd64", "arm64"}
    for versions in history.IMAGES.values():
        assert set(versions) == {"v3.3.0-aio.2", "v3.3.0-aio.1", "v3.1.0-aio.1"}
    pins = {d for row in history.IMAGES.values() for d in row.values()}
    assert len(pins) == 6 and all(re.fullmatch("[a-f0-9]{64}", d) for d in pins)
    assert history.RECOVERY_SEEDS == {
        ("arm64", version): "v3.3.0-aio.2"
        for version in ("v3.1.0-aio.1", "v3.3.0-aio.1")
    }
    with pytest.raises(ValueError, match="Unknown historical"):
        history.exercise("arm64", "aio.1", "candidate")


def simulate(
    history,
    monkeypatch,
    cpu,
    *,
    failure="126",
    logs=0,
    error=b"exec format error",
    corrupt=False,
):
    images = []
    messages = {}
    counts = []
    mounts = []

    def docker(*args, **kwargs):
        if args[0] == "image":
            return "linux/" + cpu + " " + json.dumps([args[-1]])
        if args[:2] == ("volume", "create"):
            mounts.append(f"volume-{len(mounts)}")
            return mounts[-1]
        if args[0] == "run":
            assert "--pull=never" in args
            assert len(mounts) == 3
            assert all(any(arg.startswith(m + ":") for arg in args) for m in mounts)
            images.append(args[-1])
            counts.append(0)
        if args[0] == "inspect":
            return "true"
        if args[0] == "wait":
            return failure
        if args[0] == "exec" and args[2] == "curl":
            if args[-1].endswith("/health"):
                return '{"status":"ok"}'
            if args[-1].endswith("/messages"):
                payload = json.loads(args[args.index("-d") + 1])
                key = str(len(messages))
                messages[key] = {
                    "id": key,
                    "content": payload["messages"][0]["content"],
                }
                return json.dumps([messages[key]])
            if "/messages/" in args[-1]:
                counts[-1] += 1
                key = args[-1].rsplit("/", 1)[-1]
                msg = messages[key].copy()
                if corrupt and key == "1" and images.count("candidate") == 2:
                    msg["content"] = "lost"
                return json.dumps(msg)
            return "{}"
        return ""

    monkeypatch.setattr(history, "docker", docker)
    monkeypatch.setattr(
        history,
        "subprocess",
        SimpleNamespace(
            run=lambda *a, **k: SimpleNamespace(
                returncode=logs, stdout=b"", stderr=error
            )
        ),
    )
    return images, counts


@pytest.mark.parametrize("cpu", ["amd64", "arm64"])
@pytest.mark.parametrize("version", ["v3.3.0-aio.2", "v3.3.0-aio.1", "v3.1.0-aio.1"])
def test_recreation_and_seed_identity(history, monkeypatch, cpu, version, capsys):
    images, counts = simulate(history, monkeypatch, cpu)
    history.exercise(cpu, version, "candidate")
    seed = history.RECOVERY_SEEDS.get((cpu, version), version)
    recovery = version != seed
    refs = [seed, version] if recovery else [version]
    assert images == [
        *("dub19/honcho-aio@sha256:" + history.IMAGES[cpu][tag] for tag in refs),
        "candidate",
        "candidate",
    ]
    assert counts == ([1, 0, 2, 2] if recovery else [1, 2, 2])
    result = "recovery" if recovery else "upgrade"
    assert f"Verified {cpu} {version} {result} seed {seed}" in capsys.readouterr().out


@pytest.mark.parametrize(
    "fault",
    [{"failure": "0"}, {"failure": ""}, {"error": b"timeout"}, {"logs": 1}],
)
def test_unexpected_failure_cannot_substitute_for_wrong_binary(
    history, monkeypatch, fault
):
    images, _ = simulate(history, monkeypatch, "arm64", **fault)
    with pytest.raises(RuntimeError, match="Expected historical binary failure"):
        history.exercise("arm64", "v3.1.0-aio.1", "candidate")
    assert "candidate" not in images


def test_new_write_must_survive_recreation(history, monkeypatch):
    simulate(history, monkeypatch, "amd64", corrupt=True)
    with pytest.raises(RuntimeError, match="Incorrect persisted message"):
        history.exercise("amd64", "v3.1.0-aio.1", "candidate")


@pytest.mark.parametrize("cpu", ["amd64", "arm64"])
@pytest.mark.parametrize(
    "reason", ["429 Too Many Requests", "unexpected EOF", "unknown", "deadline"]
)
def test_second_registry_requires_same_historical_digest(
    history, monkeypatch, capsys, cpu, reason
):
    tag = "v3.1.0-aio.1"
    pin = "@sha256:" + history.IMAGES[cpu][tag]
    primary, mirror = ("dub19/honcho-aio" + pin, "ghcr.io/wgross19/honcho-aio" + pin)
    calls = []

    def run(argv, **opts):
        calls.append(argv)
        assert opts["stdin"] is subprocess.DEVNULL
        if argv[-1] == primary:
            if reason == "deadline":
                raise subprocess.TimeoutExpired("untrusted-output", 300)
            return SimpleNamespace(returncode=1, stderr=reason + " untrusted-output")
        assert argv[-1] == mirror
        value = "linux/" + cpu + " " + json.dumps(["other/alias" + pin, mirror])
        return SimpleNamespace(returncode=0, stdout=value if argv[1] == "image" else "")

    monkeypatch.setattr(history.subprocess, "run", run)
    for _ in range(3):
        assert history.historical_image(cpu, tag) == mirror
    assert calls[:2] == [["docker", "pull", "-q", ref] for ref in (primary, mirror)]
    assert len(calls) == 3 and calls[2][1:3] == ["image", "inspect"]
    log = capsys.readouterr().out
    assert "untrusted-output" not in log
    assert "Verified historical pull " + cpu + " " + mirror in log


@pytest.mark.parametrize(
    "fault,attempts",
    [
        ("manifest unknown", 2),
        ("checksum failed", 1),
        ("digest mismatch", 1),
        ("no space left", 1),
    ],
)
def test_missing_or_invalid_pinned_history_never_runs(
    history, monkeypatch, fault, attempts
):
    calls = []

    def run(argv, **opts):
        calls.append(argv)
        return SimpleNamespace(returncode=1, stderr=fault)

    monkeypatch.setattr(history.subprocess, "run", run)
    with pytest.raises(RuntimeError):
        history.historical_image("arm64", "v3.1.0-aio.1")
    assert len(calls) == attempts
    assert all(
        row[1] == "pull"
        and row[-1].endswith("@sha256:" + history.IMAGES["arm64"]["v3.1.0-aio.1"])
        for row in calls
    )


@pytest.mark.parametrize(
    "platform, wrong",
    [("linux/arm64", False), ("windows/amd64", False), ("linux/amd64", True)],
)
def test_unexpected_historical_content_is_terminal(
    history, monkeypatch, platform, wrong
):
    calls = []

    def docker(*args, **kwargs):
        calls.append(args)
        if args[0] == "pull":
            return ""
        return (
            platform
            + " "
            + json.dumps([args[-1].replace("dub19/", "other/") if wrong else args[-1]])
        )

    monkeypatch.setattr(history, "docker", docker)
    with pytest.raises(RuntimeError, match="Unexpected historical"):
        history.historical_image("amd64", "v3.1.0-aio.1")
    assert [args[0] for args in calls] == ["pull", "image"]
