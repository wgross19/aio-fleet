import importlib
import json
from contextlib import contextmanager
from pathlib import Path

import pytest
import yaml


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.syspath_prepend(str(Path("infra/runtime").resolve()))
    return importlib.import_module("settings_replay")


@pytest.mark.parametrize("env", ["RUNNER_ENVIRONMENT", "DOCKER_HOST", "DOCKER_CONTEXT"])
def test_refuse_external_docker(replay, monkeypatch, env):
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setenv(env, "external")
    with pytest.raises(RuntimeError, match="Disposable"):
        replay.main()


def test_catalog_layouts(replay, capsys):
    replay.verify_history(replay.FAST, {"CRW_AUTH__API_KEYS": "test"})
    replay.verify_history(replay.HONCHO, {"AUTH_JWT_SECRET": "test"})
    output = capsys.readouterr().out
    for n in (2, 3, 6):
        assert f"{n} revisions" in output
    with pytest.raises(RuntimeError, match="Unrecognized"):
        replay.verify_history(replay.FAST, {"CRW_SERVER__PORT": "3000"})


def test_only_known_engine_refusal(replay):
    assert replay.engine_refused("expected a sequence for key search.github_engines")
    assert not replay.engine_refused("expected a sequence for key auth.api_keys")
    assert not replay.engine_refused("search.research_engines permission denied")


@pytest.mark.parametrize("failure", ["missing", "second", None])
def test_search_requires_both_keys_and_rejects_anonymous(replay, monkeypatch, failure):
    calls = []

    def fake(cid, url, body=None, token=None):
        if url.endswith("/health"):
            return 200, ""
        calls.append(token)
        if (
            token == "invalid-fixture"
            or (not token and failure != "missing")
            or token == failure == "second"
        ):
            return 401, ""
        row = {"title": "OrbitalFixture572", "url": "https://example.org/orbital"}
        return 200, json.dumps({"success": True, "data": {"results": [row]}})

    monkeypatch.setattr(replay, "request", fake)

    def docker(op, flag, field, cid):
        assert (op, flag, cid) == ("inspect", "-f", "test")
        return {"{{.Image}}": "expected", "{{.State.Health.Status}}": "healthy"}[field]

    monkeypatch.setattr(replay, "docker", docker)
    args = ("test", "expected", "3000", ["first", "second"])
    if failure:
        with pytest.raises(RuntimeError):
            replay.healthy(*args)
    else:
        replay.healthy(*args)
        assert calls == [None, "invalid-fixture", "first", "second"]


def test_retained_secret_recovery(replay, monkeypatch):
    seen = []
    checks = []

    class Case:
        network = "test"
        extra = ()

        def __init__(self):
            self.env = {}

        def seed(self, cid):
            checks.append("seed")

        def check(self, cid, edited=False):
            checks.append("edited" if edited else "original")

        def edit(self, cid):
            checks.append("edit")

    @contextmanager
    def fake(image, network, paths, env, extra):
        assert paths == {"/data/postgres": "db"}
        seen.append(env["AUTH_JWT_SECRET"])
        yield "test"

    monkeypatch.setattr(replay, "Memory", lambda *_: Case())
    monkeypatch.setattr(replay, "volumes", lambda *_: {"/data/postgres": "db"})
    monkeypatch.setattr(replay, "wait_ready", lambda *_: None)
    monkeypatch.setattr(replay, "boot", fake)
    monkeypatch.setattr(
        replay, "docker", lambda op, *_, **kw: "1" if op == "wait" else seen[0]
    )
    monkeypatch.setattr(
        replay, "messages", lambda _: "Credential override conflicts with stored value."
    )
    replay.honcho(None, None)
    assert checks == ["seed", "original", "edit", "edited"]
    assert seen[0] and seen[0] == seen[3]
    assert seen[1] == "" and seen[2] and seen[2] != seen[0]


def test_native_read_only_workflow():
    workflow = yaml.safe_load(Path(".github/workflows/settings-replay.yml").read_text())
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["replay"]
    matrix = job["strategy"]["matrix"]
    assert matrix["exclude"] == [{"app": "fastcrw-aio", "runner": "ubuntu-24.04-arm"}]
    assert all(len(row["sha"]) == 40 for row in matrix["include"])
    settings, capacity = job["steps"][-2:]
    assert "!= 'gbrain-aio'" in settings["if"]
    assert "!cancelled() && steps.build.outcome == 'success'" in capacity["if"]
