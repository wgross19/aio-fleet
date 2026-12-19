import importlib
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml


@pytest.fixture
def trial(monkeypatch):
    monkeypatch.syspath_prepend(str(Path("infra/runtime").resolve()))
    return importlib.import_module("capacity")


@pytest.mark.parametrize(
    "app,mib", [("fastcrw-aio", 512), ("gbrain-aio", 1536), ("honcho-aio", 1280)]
)
def test_limits(trial, app, mib):
    assert trial.limits(app) == [
        "--cpus",
        "1",
        "--memory",
        f"{mib}m",
        "--memory-swap",
        f"{mib}m",
    ]
    trial.validate(
        app, "100000 100000", str(mib * 1024**2), "0", "low 2\noom 0\noom_kill 0"
    )


@pytest.mark.parametrize(
    "index,value",
    [
        (0, "0 0"),
        (0, "200000 100000"),
        (0, "max 100000"),
        (1, "0"),
        (2, "1"),
        (3, "oom 1\noom_kill 0"),
        (3, "oom 0\noom_kill 1"),
        (3, "oom 0"),
    ],
)
def test_fail_on_missing_or_wrong_counters(trial, index, value):
    args = ["100000 100000", str(512 * 1024**2), "0", "oom 0\noom_kill 0"]
    args[index] = value
    with pytest.raises((RuntimeError, ValueError)):
        trial.validate(trial.fast.APP, *args)


def test_repetition(trial, monkeypatch):
    clock = iter(range(12))
    monkeypatch.setattr(trial.time, "monotonic", lambda: next(clock))
    times = []
    calls = []
    trial.exercise(times, lambda: calls.append(True))
    assert times == [1000] * 6 and calls == [True] * 6


@pytest.mark.parametrize("app", ["gbrain-aio", "honcho-aio"])
def test_waits_for_gbrain_snapshot_only(trial, monkeypatch, app):
    calls = []
    case = SimpleNamespace(
        env={},
        network="none",
        extra=(),
        seed=lambda _: calls.append("seed"),
        check=lambda _: calls.append("read"),
    )
    monkeypatch.setattr(trial, "Brain", lambda: case)
    monkeypatch.setattr(trial, "Memory", lambda *args: case)
    monkeypatch.setattr(trial, "seed_brain", lambda *args: None)
    monkeypatch.setattr(trial, "volumes", lambda *args: {})
    monkeypatch.setattr(trial, "run", lambda *args: nullcontext(("install", [])))
    monkeypatch.setattr(
        trial,
        "wait_for_snapshot_storage",
        lambda cid: calls.append(("storage", cid)),
    )

    def stop(*args, **kwargs):
        assert args == ("exec", "install", "aio", "backup", "create")
        raise RuntimeError("backup started")

    monkeypatch.setattr(trial, "docker", stop)
    with pytest.raises(RuntimeError, match="backup started"):
        trial.stateful(app, "fixture", None)
    expected = ["seed", *(["read"] * trial.REPEATS)]
    if app == trial.GBRAIN:
        expected.append(("storage", "install"))
    assert calls == expected


def test_capacity_preserves_pre_consent_peak(trial, monkeypatch):
    import aio_fleet.release_build as release

    cid = "a" * 64
    calls = []

    def docker(*args):
        return {"run": cid, "inspect": "verified", "image": "123"}.get(args[0], "")

    def wait(container, identity, capture):
        assert container == cid and identity == "seed"
        capture()
        calls.append("restart")

    counters = iter([(800, 30, 10), (300, 5, 12), (600, 80, 20)])

    def sample(*args):
        peak, cpu, size = next(counters)
        return {"peak_memory_bytes": peak, "cpu_usec": cpu, "data_bytes": size}

    monkeypatch.setattr(trial, "docker", docker)
    monkeypatch.setattr(trial, "wait_ready", lambda *_: None)
    monkeypatch.setattr(trial, "sample", sample)
    monkeypatch.setattr(trial, "wait_for_snapshot_source", wait)
    monkeypatch.setattr(trial, "audit", lambda *_: calls.append("audit"))
    monkeypatch.setattr(release, "diagnostics", lambda *_: None)
    reports = []
    with trial.run(
        trial.GBRAIN, "verified", {}, {}, "none", [], "install", reports, "seed"
    ) as (_, samples):
        samples.extend([1] * trial.REPEATS)
    assert calls == ["audit", "restart", "audit", "audit"]
    assert reports[0]["peak_bytes"] == 800 and reports[0]["cpu_usec"] == 110
    assert reports[0]["data_before"] == 10 and reports[0]["data_after"] == 20


@pytest.mark.parametrize("env", ["RUNNER_ENVIRONMENT", "DOCKER_HOST", "DOCKER_CONTEXT"])
def test_reject_non_hosted_or_remote(trial, monkeypatch, env):
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setenv(env, "invalid")
    with pytest.raises(RuntimeError, match="Disposable"):
        trial.main()


def test_capacity_workflow():
    wf = yaml.safe_load(Path(".github/workflows/settings-replay.yml").read_text())
    assert wf["permissions"] == {"contents": "read"}
    assert {
        "infra/runtime/capacity.py",
        "tests/test_capacity.py",
        "src/aio_fleet/baselines.py",
        "infra/runtime/migration_replay.py",
    } <= set(wf[True]["pull_request"]["paths"])
    steps = wf["jobs"]["replay"]["steps"]
    assert steps[-1]["run"] == "python infra/runtime/capacity.py"
    assert "steps.build.outcome == 'success'" in steps[-1]["if"]
