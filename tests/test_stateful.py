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


def test_provider(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "infra/runtime"))
    import fixture_provider as provider

    embed = "/v1/embeddings"
    body = {"model": "fixture-embedding", "input": ["one", "two"]}
    data = provider.reply(embed, body)["data"]
    assert [entry["index"] for entry in data] == [0, 1]
    assert all(len(entry["embedding"]) == 768 for entry in data)
    assert data[0]["embedding"] != data[1]["embedding"]
    assert data == provider.reply(embed, body)["data"]
    chat = "/v1/chat/completions"
    text = '<message idx="1">indigo813</message><message idx="2">saffron419</message>'
    query = {"model": "fixture-chat", "messages": [{"content": text}]}
    msg = provider.reply(chat, query)["choices"][0]["message"]
    assert json.loads(msg["content"])["explicit"] == [
        {
            "source_indices": [2],
            "content": "The pilot prefers saffron419 for the cabin.",
        }
    ]
    for path, req in [
        ("/invalid", query),
        (chat, body),
        (embed, query),
        (embed, {**body, "input": []}),
        (chat, {**query, "messages": [{"content": "unrecognized"}]}),
    ]:
        with pytest.raises(ValueError):
            provider.reply(path, req)


def test_timeout_does_not_print_argv(monkeypatch):
    def failed(args, **kwargs):
        raise trial.subprocess.TimeoutExpired(args, 1)

    monkeypatch.setattr(trial.subprocess, "run", failed)
    with pytest.raises(RuntimeError, match="^Docker exec timed out$"):
        trial.docker("exec", "hidden-argument")


@pytest.mark.parametrize("flags", ["f|t|f", "t|f|f", "t|t|t"])
def test_honcho_requires_both_vectors_and_clean_queue(monkeypatch, flags):
    from types import SimpleNamespace

    case = trial.Memory.__new__(trial.Memory)
    case.server = SimpleNamespace(rejected=0)
    case.keys = [("id", "content")]
    case.authenticated = lambda *args: {"id": "id", "content": "content"}
    case.stored = lambda *args: flags
    monkeypatch.setattr(trial, "request", lambda *args, **kwargs: (401, ""))
    with pytest.raises(RuntimeError, match="Restored vector"):
        case.check("restored")


def test_page_needs_the_current_content_and_revision():
    def read(content="new", disk="new", rev="abc"):
        response = {
            "content": [{"text": json.dumps({"content": content, "revision": rev})}]
        }
        return trial.page_revision(response, disk, "new", "old")

    assert read() == "abc"
    for case in ({"disk": "old"}, {"content": "old new"}, {"rev": ""}, {"rev": None}):
        with pytest.raises(RuntimeError):
            read(**case)


def test_gbrain_edits_must_supply_the_read_revision(monkeypatch):
    calls = []
    monkeypatch.setattr(trial, "gcli", lambda *args, **kwargs: calls.append(args))
    monkeypatch.setattr(trial, "docker", lambda *args: "new")
    trial.write_page("restored", "new", "known-revision")
    assert calls[0][-2:] == ("--expected-revision", "known-revision")
    assert "--force" not in calls[0]


@pytest.mark.parametrize("app", [trial.HONCHO, trial.GBRAIN])
def test_copy_only_into_empty_volumes(monkeypatch, app):
    calls = []
    monkeypatch.setattr(trial, "docker", lambda *args: calls.append(args))
    target = {path: str(i) for i, path in enumerate(trial.MOUNTS[app])}
    trial.copy_restore("image", app, "20261215T120000Z-manual", "input", target)
    (command,) = calls
    assert "input:/input:ro" in command
    for path, vol in target.items():
        assert f"type=volume,src={vol},dst={path},volume-nocopy" in command
    assert any("Target not empty" in arg for arg in command)


@pytest.mark.parametrize("failure", ["owner", "path", "source", "lock", "state"])
def test_wrong_writer_is_never_transferred(failure):
    binding = {
        "source_id": "brain",
        "local_path": "/source/brain",
        "owner_host_id": "host",
    }
    doc = {
        "bindings": [binding],
        "admin_state": "a" * 64,
        "local_host_id": "host",
        "admin_lock": {"locked": False},
    }
    assert trial.writer_state(doc) == (binding, "a" * 64)
    if failure == "lock":
        doc["admin_lock"]["locked"] = True
    elif failure == "state":
        doc["admin_state"] = "bad"
    else:
        binding[
            {"owner": "owner_host_id", "path": "local_path", "source": "source_id"}[
                failure
            ]
        ] = "other"
    with pytest.raises(RuntimeError):
        trial.writer_state(doc)


def test_uploaded_file_identity_checks_the_message_id(monkeypatch):
    case = trial.Memory.__new__(trial.Memory)
    case.keys = [("invalid id", "content")]
    monkeypatch.setattr(
        trial, "docker", lambda *args: pytest.fail("No query for an invalid id")
    )
    with pytest.raises(RuntimeError, match="Unexpected message ID"):
        case.upload("restored")


def test_attachment_mismatch_stops_the_rehearsal(monkeypatch):
    case = trial.Brain()
    monkeypatch.setattr(trial, "docker", lambda *args: "0" * 64)
    with pytest.raises(RuntimeError, match="Chart bytes changed"):
        case.check("restored")
