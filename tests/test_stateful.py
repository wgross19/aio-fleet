import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "stateful", ROOT / "infra/runtime/stateful.py"
)
trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trial)


@pytest.mark.parametrize("sse", [False, True])
def test_mcp_identity(sse):
    val = {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}

    def wire(doc):
        return ("event: message\ndata: " if sse else "") + json.dumps(doc)

    assert trial.rpc_result(wire(val), 1) == val["result"]
    for change in [
        {"id": 2},
        {"id": True},
        {"error": {}},
        {"jsonrpc": "1.0"},
        {"result": None},
    ]:
        with pytest.raises(RuntimeError):
            trial.rpc_result(wire({**val, **change}), 1)
    if sse:
        with pytest.raises(RuntimeError):
            trial.rpc_result(wire(val) + "\n\n" + wire(val), 1)


def test_disposable_runner(monkeypatch):
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    with pytest.raises(RuntimeError):
        trial.main()
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setenv("DOCKER_HOST", "tcp://elsewhere")
    with pytest.raises(RuntimeError):
        trial.main()


def test_reject_mixed_storage():
    for point, dests in [
        ("../bad", {}),
        ("20261215T120000Z-manual", {"/data/aio": "a", "/source/brain": "a"}),
        ("20261215T120000Z-manual", {"/data/aio": "a", "/source/brain": "b"}),
    ]:
        with pytest.raises(RuntimeError):
            trial.copy_restore("invalid", trial.GBRAIN, point, "b", dests)


def test_read_only_native():
    body = (ROOT / ".github/workflows/stateful-restore.yml").read_text()
    spec = yaml.safe_load(body)
    assert spec["permissions"] == {"contents": "read"}
    assert not any(
        p in body
        for p in ("secrets.", "environment:", "--push", "packages:", "login-action")
    )
    job = spec["jobs"]["restore"]
    assert job["strategy"]["matrix"]["runner"] == ["ubuntu-24.04", "ubuntu-24.04-arm"]
    assert all(
        s["with"]["persist-credentials"] is False for s in job["steps"] if "uses" in s
    )
