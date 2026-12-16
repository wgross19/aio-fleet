import importlib
from pathlib import Path

import pytest
import yaml


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path("infra/runtime").resolve()))
    return importlib.import_module("fastcrw_upgrade")


def test_inputs_and_scope(probe):
    wf = yaml.safe_load(Path(".github/workflows/fastcrw-upgrade.yml").read_text())
    job = wf["jobs"]["upgrade"]
    assert wf["permissions"] == {"contents": "read"}
    assert job["runs-on"] == "ubuntu-24.04"
    assert job["env"]["WRAPPER"] == "02798b3faf32d4f72be428451a9b4af9a307cb56"
    assert [s["version"] for s in job["strategy"]["matrix"]["include"]] == [
        "v0.49.3",
        "v0.56.2",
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
        probe.main()


@pytest.mark.parametrize("fault", [None, "health", "public", "key", "image", "marker"])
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
        return (
            200,
            '{"data":"wrong"}' if fault == "marker" else '{"data":"OrbitalFixture572"}',
        )

    monkeypatch.setattr(probe, "docker", docker)
    monkeypatch.setattr(probe, "request", request)
    monkeypatch.setattr(probe.time, "sleep", lambda _: None)
    if fault:
        with pytest.raises(RuntimeError):
            probe.healthy("c", "test", "3311", ["first", "second"])
    else:
        probe.healthy("c", "test", "3311", ["first", "second"])
