import importlib
from pathlib import Path

import pytest
import yaml


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.syspath_prepend(str(Path("infra/runtime").resolve()))
    return importlib.import_module("migration_replay")


def test_mount_history(replay):
    layouts = list(replay.layouts())
    assert len(layouts) == 6
    assert len({r for refs, *_ in layouts for r in refs}) == 12
    assert (
        sum(len(refs) for refs, paths, _, _ in layouts if "/data/postgres:rw" in paths)
        == 3
    )
    assert (
        sum(
            len(refs)
            for refs, paths, env, _ in layouts
            if "/data/aio:rw" in paths and "AIO_APPDATA" not in env
        )
        == 4
    )
    assert any(
        refs[0].startswith("755a00a") and source == "/my-brain"
        for refs, _, _, source in layouts
    )


@pytest.mark.parametrize("env", ["RUNNER_ENVIRONMENT", "DOCKER_HOST", "DOCKER_CONTEXT"])
def test_no_untrusted_runner(replay, monkeypatch, env):
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setenv(env, "other")
    with pytest.raises(RuntimeError, match="Disposable"):
        replay.main()


@pytest.mark.parametrize("witness", ["0", "1", "2"])
def test_only_interrupt_inside_observed_ddl(replay, monkeypatch, witness):
    calls = []

    def fake(*args):
        calls.append(args)
        return "137" if "{{.State.ExitCode}}" in args else "true"

    monkeypatch.setattr(replay, "docker", fake)
    monkeypatch.setattr(replay, "query", lambda cid, sql: witness)
    monkeypatch.setattr(replay, "diagnostics", lambda cid: None)
    monkeypatch.setattr(replay.time, "sleep", lambda duration: None)
    if witness == "1":
        replay.interrupt("owned")
        assert ("kill", "--signal=KILL", "owned") in calls
    else:
        with pytest.raises(RuntimeError, match="witness"):
            replay.interrupt("owned")
        assert not any(c[0] == "kill" for c in calls)


def test_isolated_matrix():
    body = Path(".github/workflows/migration-replay.yml").read_text()
    wf = yaml.safe_load(body)
    assert wf["permissions"] == {"contents": "read"}
    assert not any(
        token in body
        for token in ("environment:", "login-action", "secrets.", "--push", "packages:")
    )
    matrix = wf["jobs"]["replay"]["strategy"]["matrix"]
    assert matrix["app"] == ["gbrain-aio", "honcho-aio"]
    assert matrix["runner"] == ["ubuntu-24.04", "ubuntu-24.04-arm"]
    assert "HONCHO_GIT_SHA=134d63f7685f9d4dd0b80aab5192da95fb305f5e" in body


def test_readonly_mount_and_runtime_receipt(replay):
    paths = {"/session-logs": "logs", "/data/aio": "saved"}
    assert replay.mount_flags(paths) == [
        "-v",
        "logs:/session-logs:ro",
        "-v",
        "saved:/data/aio",
    ]
    actual = [
        {"Type": "volume", "Name": "logs", "Destination": "/session-logs", "RW": False},
        {"Type": "volume", "Name": "saved", "Destination": "/data/aio", "RW": True},
    ]
    replay.verify_mounts(paths, actual)
    for incorrect in (
        [],
        actual[1:],
        [{**actual[0], "RW": True}, actual[1]],
        [actual[0], {**actual[1], "RW": False}],
        [actual[0], {**actual[1], "Name": "empty"}],
        [{**actual[0], "Type": "bind"}, actual[1]],
    ):
        with pytest.raises(RuntimeError, match="volume or write mode"):
            replay.verify_mounts(paths, incorrect)
