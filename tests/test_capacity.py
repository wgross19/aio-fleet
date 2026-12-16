import importlib
from pathlib import Path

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
