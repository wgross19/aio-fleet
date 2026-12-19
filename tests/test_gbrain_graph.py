"""Split predecessor trials use only new volumes and the verified native archive."""

import importlib
import json
import subprocess
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, call

import pytest

OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64


@pytest.fixture
def graph(monkeypatch):
    monkeypatch.syspath_prepend(str(Path("infra/runtime").resolve()))
    return importlib.import_module("gbrain_graph")


def paths(graph, n):
    return {path: f"{n + i:064x}" for i, path in enumerate(graph.SPLIT)}


@pytest.mark.parametrize("fault", [None, "host", "platform", "config", "arch", "app"])
def test_archive_binding(graph, monkeypatch, tmp_path, fault):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP", graph.GBRAIN)
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setenv("DOCKER_HOST", "outside" if fault == "host" else "")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.setattr(
        graph.platform, "machine", lambda: "aarch64" if fault == "arch" else "x86_64"
    )
    facts = {
        "app": graph.GBRAIN,
        "platform": "linux/amd64",
        "revision": "a" * 40,
        "config": NEW,
    }
    if fault in facts:
        facts[fault] = "wrong"
    Path("candidate.json").write_text(json.dumps(facts))
    trial = Mock()
    monkeypatch.setattr(graph, "split_trial", trial)
    if fault:
        with pytest.raises(RuntimeError):
            graph.main(OLD, NEW, "343")
        trial.assert_not_called()
    else:
        graph.main(OLD, NEW, "343")
        trial.assert_called_once_with(OLD, NEW, 343)


def test_separate_cold_roots(graph, monkeypatch):
    replay = importlib.import_module("schema_replay")
    docker = Mock()
    monkeypatch.setattr(replay, "docker", docker)
    old, new = paths(graph, 0), paths(graph, 4)
    graph.cold_copy(NEW, old, new, "prepare")
    args = docker.call_args.args
    assert args[:6] == ("run", "--rm", "--network", "none", "--entrypoint", "python3")
    assert args[-2:] == ("prepare", "split")
    for v in old.values():
        assert any(x.startswith(v + ":/origin-") and x.endswith(":ro") for x in args)
    assert sum("volume-nocopy" in a for a in args) == 4
    for bad in (
        old,
        {**new, graph.PG: old[graph.HOME]},
        {**new, graph.PG: "/host/path"},
    ):
        with pytest.raises(RuntimeError):
            graph.cold_copy(NEW, old, bad, "prepare")
    assert docker.call_count == 1


@pytest.mark.parametrize("schema", [294, 331, 343, 295])
def test_original_home_and_recovery_never_swap_writers(graph, monkeypatch, schema):
    events = Mock()
    for name in (
        "boot",
        "volumes",
        "identity",
        "require_accounts",
        "docker",
        "client",
        "edit_default",
        "query",
        "read_client",
        "settled",
        "cold_copy",
        "verify_graph",
    ):
        monkeypatch.setattr(graph, name, getattr(events, name))
    old, branch, clone = paths(graph, 0), paths(graph, 4), paths(graph, 8)
    events.volumes.side_effect = [old, branch, clone]
    events.boot.side_effect = [nullcontext(i) for i in range(5)]
    events.query.return_value = str(schema)
    events.client.side_effect = ["reader", "writer"]
    events.identity.return_value = "before"
    if schema == 295:
        with pytest.raises(RuntimeError):
            graph.split_trial(OLD, NEW, schema)
        assert not events.mock_calls
        return
    graph.split_trial(OLD, NEW, schema)
    assert events.require_accounts.call_count == int(schema == 294)
    op = "prepare" if schema == 294 else "copy"
    assert events.cold_copy.call_args_list == [
        call(NEW, old, branch, op),
        call(NEW, old, clone, op),
    ]
    active, recovery = (
        {**old, graph.PG: branch[graph.PG]},
        {**branch, graph.PG: old[graph.PG]},
    )
    assert set(active.values()).isdisjoint(recovery.values())
    checks = [(c.args[1], c.args[2]) for c in events.boot.call_args_list]
    assert checks == [
        (OLD, old),
        (NEW, clone),
        (NEW, active),
        (NEW, active),
        (OLD, recovery),
    ]
    assert all("AIO_APPDATA" not in c.args[3] for c in events.boot.call_args_list)
    assert events.verify_graph.call_args_list == [
        call(i, "before", "reader", copied=i == 1) for i in [1, 2, 3]
    ]
    assert events.edit_default.call_args_list == [
        call(2, "writer", "before"),
        call(3, "writer", "after"),
    ]
    assert events.read_client.call_args_list == [call(0, "reader"), call(4, "reader")]


@pytest.mark.parametrize("copied", [True, False])
@pytest.mark.parametrize("fault", [None, "drift", "wrong-state", "exposed"])
def test_graph_grant_requires_original_writer(graph, monkeypatch, copied, fault):
    events = Mock()
    for name in ("verify_runtime", "identity", "read_client", "docker", "request"):
        monkeypatch.setattr(graph, name, getattr(events, name))
    events.identity.return_value = "changed" if fault == "drift" else "before"
    status = (
        {"state": "legacy_import_pending"}
        if copied != (fault == "wrong-state")
        else {"state": "unregistered_mount", "graph_pending": True}
    )
    events.docker.return_value = json.dumps(status)
    events.request.return_value = (200 if fault == "exposed" else 503, "")
    if fault in ("drift", "wrong-state") or (copied and fault == "exposed"):
        with pytest.raises(RuntimeError):
            graph.verify_graph("cid", "before", "grant", copied=copied)
        events.read_client.assert_not_called()
    else:
        graph.verify_graph("cid", "before", "grant", copied=copied)
        assert events.request.call_count == (2 if copied else 0)
        assert events.read_client.call_count == int(not copied)
        for probe in events.request.call_args_list:
            assert probe.kwargs["cert"] == "/config/caddy/certs/cert.pem"


@pytest.mark.parametrize("phase", ["before", "after"])
@pytest.mark.parametrize(
    "fault",
    [None, "outside", "no-job", "existing", "create", "stale", "slug", "client"],
)
def test_real_committed_job_for_this_edit(graph, monkeypatch, phase, fault):
    events = Mock()
    for name in ("query", "connect", "edit_known_page"):
        monkeypatch.setattr(graph, name, getattr(events, name))
    monkeypatch.setattr(graph.time, "sleep", lambda *_: None)
    root = (
        "/var/lib/gbrain/.gbrain/content/11111111-2222-3333-4444-555555555555/default"
    )
    writer = ["author", "synthetic"]

    def edit(cid, invoke, when, source, path):
        assert (cid, when, source, path) == ("cid", phase, "default", root)
        if phase == "before":
            invoke(2, "put_page", request_id="create", slug="trial-before")
        assert events.query.call_count == 1
        invoke(
            4, "put_page", request_id="edit", slug="trial-before", expected_revision="a"
        )
        invoke(
            6,
            "put_page",
            request_id="stale",
            slug="trial-before",
            expected_revision="a",
        )
        assert events.query.call_count == 2

    events.edit_known_page.side_effect = edit
    job = {
        "no-job": "",
        "existing": "5|edit|trial-before|author",
        "create": "7|create|trial-before|author",
        "stale": "7|stale|trial-before|author",
        "slug": "7|edit|another|author",
        "client": "7|edit|trial-before|other",
    }.get(fault, "6|create|trial-before|author\n7|edit|trial-before|author")
    events.query.side_effect = [
        "/my-brain" if fault == "outside" else root,
        "4\n5",
        "",
    ] + [job] * 29
    if fault:
        with pytest.raises(RuntimeError):
            graph.edit_default("cid", writer, phase)
        assert events.edit_known_page.call_count == int(fault != "outside")
    else:
        graph.edit_default("cid", writer, phase)
        assert events.query.call_args_list[1] == call(
            "cid", "SELECT id FROM public.minion_jobs", "gbrain"
        )
        assert events.query.call_count == 4
        sql = events.query.call_args.args[1]
        for token in (
            "r.request_id",
            "r.state='committed'",
            "s.incarnation=r.source_incarnation",
            "r.recovery IS NULL",
            "r.source_id='default'",
            "j.data->>'slug'=r.slug",
            "persistence_request_id",
            "j.idempotency_key='facts-absorb:write:' || CAST(r.id AS text)",
            "mcp:put_page",
            "j.name='facts-absorb'",
        ):
            assert token in sql


@pytest.mark.parametrize("mode", ["standalone", "archive", "invalid", "arm64"])
def test_only_verified_archive_runs_split_after_cold_recovery(tmp_path, mode):
    """Run the actual shell gates with no daemon, credentials or image."""
    script = Path("infra/runtime/gbrain-history.sh").read_text()
    verify = script[script.index('\noriginal="') : script.index("trial() (")]
    start = script.index('  if "$staged"; then')
    recover = script[start : script.index("\n  fi\n", start) + 6]
    harness = r"""
set -euo pipefail
mode=$1
candidate=new
old_config=old
source_image=source
initial_schema=343
migrated=355
arch=amd64
staged=true
name=fixture
GITHUB_WORKFLOW_REF=owner/repo/.github/workflows/gbrain-history.yml@refs/heads/test
if [[ $mode != standalone ]]; then APP=gbrain-aio; fi
if [[ $mode == arm64 ]]; then arch=arm64; fi
python3() {
  echo "$*"
  [[ "$mode" != invalid ]]
}
fresh_copy() { echo "copy $1"; }
archive() { echo "$*"; }
verify_recovered() { echo "recover $1"; }
start() { test "$1" = source; }
stop() { :; }
sql() { :; }
docker() { :; }
original_file() { :; }
"""
    result = subprocess.run(
        ["bash", "-c", harness + verify + recover, "_", mode],
        cwd=tmp_path,
        check=False,
        env={},
        text=True,
        capture_output=True,
    )
    checks = [] if mode == "standalone" else ["infra/runtime/gbrain_config.py new"]
    if mode != "invalid":
        checks += [
            "interrupt 355",
            "copy restore",
            "recover 301",
            "recover 605",
            "Verified independent cold recovery on the matching "
            + mode
            + " image and recreation",
        ]
    if mode == "archive":
        checks += ["infra/runtime/gbrain_graph.py old new 343"]
    assert result.stdout.splitlines() == checks
    assert (result.returncode == 0) == (mode != "invalid")


@pytest.mark.parametrize(
    "override",
    [
        {"RUNNER_ENVIRONMENT": "self-hosted"},
        {"DOCKER_HOST": "other"},
        {"DOCKER_CONTEXT": "other"},
    ],
)
def test_history_rejects_non_hosted_context_before_inspection(override):
    script = Path("infra/runtime/gbrain-history.sh").read_text()
    guard = script.split('candidate="$(docker image inspect', 1)[0]
    assert "docker " not in guard
    result = subprocess.run(
        ["/bin/bash", "-c", guard + "echo reached-inspection"],
        env={"RUNNER_ENVIRONMENT": "github-hosted", **override},
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1 and not result.stdout
