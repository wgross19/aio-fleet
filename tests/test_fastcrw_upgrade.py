import importlib
import json
from pathlib import Path

import pytest
import yaml


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path("infra/runtime").resolve()))
    return importlib.import_module("settings_replay")


def test_inputs_and_scope(probe):
    wf = yaml.safe_load(Path(".github/workflows/fastcrw-upgrade.yml").read_text())
    job = wf["jobs"]["upgrade"]
    assert wf["permissions"] == {"contents": "read"}
    assert job["runs-on"] == "ubuntu-24.04"
    wrapper = "6eceb2516423129a1fea4b330ec846edd66de472"
    assert job["env"]["WRAPPER"] == wrapper
    other = yaml.safe_load(Path(".github/workflows/settings-replay.yml").read_text())
    includes = other["jobs"]["replay"]["strategy"]["matrix"]["include"]
    assert [item["sha"] for item in includes if item["app"] == probe.FAST] == [wrapper]
    assert job["strategy"]["matrix"]["include"][-1]["digest"] == (
        "749b00f0572c37d9f3a31e56ad8c577ad892e957bf88f77dc1962f7c4c4866e4"
    )
    assert [s["version"] for s in job["strategy"]["matrix"]["include"]] == [
        "v0.49.3",
        "v0.56.2",
        "v0.56.3",
    ]
    assert all(
        s["with"]["persist-credentials"] is False
        for s in job["steps"]
        if "actions/checkout@" in s.get("uses", "")
    )
    assert probe.CASES["defaults"] == {**probe.ENGINE_DEFAULTS, probe.PORT: "3000"}
    assert probe.CASES["custom-port"] == {**probe.ENGINE_DEFAULTS, probe.PORT: "3311"}
    assert set(probe.CASES["blank"].values()) == {""}
    assert probe.CASES["current"] == {}


@pytest.mark.parametrize("env", ["RUNNER_ENVIRONMENT", "DOCKER_HOST", "DOCKER_CONTEXT"])
def test_no_external_runtime(probe, monkeypatch, env):
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setenv(env, "other")
    with pytest.raises(RuntimeError, match="Disposable"):
        importlib.import_module("fastcrw_upgrade").main()


def test_qualification_uses_the_same_probe(probe, monkeypatch):
    launcher = importlib.import_module("fastcrw_upgrade")
    assert launcher.fast is probe.fast
    calls = []
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    for name in ("DOCKER_HOST", "DOCKER_CONTEXT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(launcher.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(launcher, "image", lambda tag, arch: (tag, arch))
    monkeypatch.setattr(launcher, "fast", lambda config, _stack: calls.append(config))
    launcher.main()
    assert calls == [("compat:local", "amd64")]


@pytest.mark.parametrize(
    "fault",
    [None, "health", "public", "key", "image", "marker", "failed", "diagnostic"],
)
def test_exact_image_health_and_protected_search(probe, monkeypatch, fault):
    def docker(op, *args):
        if op == "exec":
            return ""
        return {
            "{{.Image}}": "other" if fault == "image" else "test",
            "{{.State.Health.Status}}": "starting" if fault == "health" else "healthy",
            "{{.State.Running}}": "true",
        }[args[1]]

    def request(cid, url, body=None, token=None):
        assert url.startswith("http://127.0.0.1:3311/")
        if url.endswith("/health"):
            return 200, ""
        if token not in ["first", "second"]:
            return (200 if fault == "public" else 401), ""
        if fault == "key" and token == "second":
            return 401, ""
        row = {"title": "OrbitalFixture572", "url": "https://example.org/orbital"}
        data = {"results": [row]}
        if fault == "marker":
            row["title"] = "wrong"
        if fault == "diagnostic":
            data = {"results": [], "diagnostic": row["title"]}
        return 200, json.dumps({"success": fault != "failed", "data": data})

    monkeypatch.setattr(probe, "docker", docker)
    monkeypatch.setattr(probe, "request", request)
    monkeypatch.setattr(probe.time, "sleep", lambda _: None)
    if fault:
        with pytest.raises(RuntimeError):
            probe.healthy("c", "test", "3311", ["first", "second"])
    else:
        probe.healthy("c", "test", "3311", ["first", "second"])
