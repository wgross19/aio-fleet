"""The native GBrain rehearsal must use disposable data with no publishing access."""

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from aio_fleet.candidate_rehearsal import FIXTURES
from aio_fleet.release_build import TRIAL

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "infra/runtime"


@pytest.fixture
def trial(monkeypatch):
    monkeypatch.syspath_prepend(str(RUNTIME))
    spec = importlib.util.spec_from_file_location(
        "gbrain_config", RUNTIME / "gbrain_config.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_staged_copy_restores_original_fixture_ownership(trial, monkeypatch):
    calls = []
    import stateful

    monkeypatch.setattr(stateful, "docker", lambda *args: calls.append(args))
    target = {
        path: f"new-{i}" for i, path in enumerate(stateful.MOUNTS[stateful.GBRAIN])
    }
    stateful.copy_restore(
        "fixture", stateful.GBRAIN, "20261215T120000Z-manual", "staged", target
    )
    (args,) = calls
    assert "staged:/input:ro" in args
    script = args[args.index("-ec") + 1]
    assert (
        script.index("Target not empty")
        < script.index("cp -a brain/.")
        < script.index("chown -R 99:100 /source/brain")
    )
    assert "99:100:600" in script


def test_snapshot_gate_checks_real_marker_transitions(trial, tmp_path):
    import stateful

    lib = tmp_path / "lib"
    home = tmp_path / "home"
    lib.mkdir()
    home.mkdir()

    def probe():
        return subprocess.run(
            ["sh", "-ec", stateful.FIRST_BOOT_RECEIPT, "_", str(lib), str(home)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    assert probe() == "legacy"
    (lib / "gbrain_index.py").touch()
    with pytest.raises(subprocess.CalledProcessError):
        probe()
    (lib / "gbrain_setup.py").touch()
    assert probe() == ""
    data = json.dumps({"state": "waiting_for_ollama", "source": "brain"})
    (home / "aio-status.json").write_text(data)
    (home / "need-first-sync").touch()
    (home / "last-doctor.json").write_text("{}")
    for name in ("graph-backfill.done", "first-doctor.done"):
        assert probe() == ""
        (home / name).touch()
    for name in ("last-doctor.json.tmp", "need-first-doctor", "need-graph-backfill"):
        (home / name).touch()
        assert probe() == ""
        (home / name).unlink()
    assert probe() == data
    (home / "last-doctor.json").write_text("")
    assert probe() == ""


def test_snapshot_waits_for_offline_source(trial, monkeypatch):
    import stateful

    states = iter(["", "", '{"state":"waiting_for_ollama","source":"brain"}'])
    pauses = []
    monkeypatch.setattr(stateful, "docker", lambda *args: next(states))
    monkeypatch.setattr(stateful.time, "sleep", pauses.append)
    stateful.wait_for_snapshot_source("fixture")
    assert pauses == [2, 2]
    monkeypatch.setattr(stateful, "docker", lambda *args: "legacy")
    with pytest.raises(RuntimeError, match="Unrecognized GBrain wrapper"):
        stateful.wait_for_snapshot_source("unknown")
    previous = iter(
        [
            "legacy",
            "51b39cefc7806fce3d3b10195553fc264b63e2babc491f8b6a7f3c988fdbca19  /usr/local/bin/gbrain-first-sync-post",
        ]
    )
    monkeypatch.setattr(stateful, "docker", lambda *args: next(previous))
    stateful.wait_for_snapshot_source("old")
    assert pauses == [2, 2]
    monkeypatch.setattr(stateful, "docker", lambda *args: "")
    with pytest.raises(RuntimeError, match="did not settle"):
        stateful.wait_for_snapshot_source("timeout")


@pytest.mark.parametrize(
    ("state", "source"),
    [
        ("waiting_for_ollama", "default"),
        ("index_incomplete", "brain"),
        ("recovery_required", "brain"),
        ("awaiting_import", "brain"),
    ],
)
def test_snapshot_never_accepts_wrong_receipt(trial, monkeypatch, state, source):
    import stateful

    raw = json.dumps({"state": state, "source": source})
    monkeypatch.setattr(stateful, "docker", lambda *args: raw)
    with pytest.raises(RuntimeError, match="Unexpected GBrain"):
        stateful.wait_for_snapshot_source("fixture")


def test_snapshot_reads_packaged_inventory_and_rejects_links(trial, tmp_path):
    import stateful

    trees = [tmp_path / d for d in ("home", "caddy", "brain")]
    for tree in trees:
        tree.mkdir()
        (tree / "item").write_text("private value")

    def read():
        return subprocess.run(
            [
                sys.executable,
                "-IB",
                "-c",
                stateful.STORAGE_SAMPLE,
                str(RUNTIME / "backup.py"),
                *map(str, trees),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    first = read()
    assert "private value" not in first and "item" not in first
    assert set(json.loads(first)) == {"home", "caddy", "brain"}
    assert read() == first
    (trees[0] / "item").write_text("different")
    second = read()
    assert json.loads(first)["home"] != json.loads(second)["home"]
    assert json.loads(first)["caddy"] == json.loads(second)["caddy"]
    (trees[2] / "bad").symlink_to(trees[0] / "item")
    with pytest.raises(subprocess.CalledProcessError):
        read()
    (trees[2] / "bad").unlink()
    trees[0].rename(tmp_path / "old")
    with pytest.raises(subprocess.CalledProcessError):
        read()


@pytest.mark.parametrize("changed", [None, "b" * 64])
def test_snapshot_requires_three_new_stable_samples(trial, monkeypatch, changed):
    import stateful

    initial = {"caddy": "a" * 64, "home": "a" * 64, "brain": "c" * 64}
    moving = {**initial, "home": changed}
    inputs = iter([initial, initial, moving, initial, initial, initial])
    calls = []

    def read(*args):
        calls.append(args)
        return json.dumps(next(inputs))

    monkeypatch.setattr(stateful, "docker", read)
    monkeypatch.setattr(stateful.time, "sleep", lambda seconds: None)
    stateful.wait_for_snapshot_storage("fixture")
    assert len(calls) == 6
    assert all(c[:5] == ("exec", "fixture", "python3", "-IB", "-c") for c in calls)
    assert calls[0][-3:] == (
        "/data/aio/gbrain-home",
        "/data/aio/caddy",
        "/source/brain",
    )


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"home": False, "caddy": None, "brain": None},
        {"home": "unknown", "brain": "a" * 64, "caddy": "a" * 64},
    ],
)
def test_snapshot_rejects_partial_or_invalid_hashes(trial, monkeypatch, bad):
    import stateful

    monkeypatch.setattr(stateful, "docker", lambda *args: json.dumps(bad))
    with pytest.raises(RuntimeError, match="Invalid snapshot"):
        stateful.wait_for_snapshot_storage("bad")


def test_snapshot_never_ignores_missing_data_or_errors(trial, monkeypatch):
    import stateful

    monkeypatch.setattr(stateful.time, "sleep", lambda seconds: None)
    pending = json.dumps({"home": "a" * 64, "caddy": "b" * 64, "brain": None})
    monkeypatch.setattr(stateful, "docker", lambda *args: pending)
    with pytest.raises(RuntimeError, match="did not settle"):
        stateful.wait_for_snapshot_storage("pending")

    def stop(*args):
        raise RuntimeError("no such file")

    monkeypatch.setattr(stateful, "docker", stop)
    with pytest.raises(RuntimeError, match="no such file"):
        stateful.wait_for_snapshot_storage("error")


def test_native_gate_uses_one_build_for_every_stage():
    path = ROOT / ".github/workflows/gbrain-history.yml"
    doc = yaml.safe_load(path.read_text())
    assert doc["permissions"] == {"contents": "read"}
    job = doc["jobs"]["upgrade"]
    assert job["strategy"]["matrix"]["runner"] == ["ubuntu-24.04", "ubuntu-24.04-arm"]
    assert "secrets." not in path.read_text() and "environment" not in job
    checkout = [s for s in job["steps"] if "uses" in s]
    for step in checkout:
        assert re.fullmatch(r"actions/checkout@[a-f0-9]{40}", step["uses"])
        assert not step["with"]["persist-credentials"]
    assert checkout[1]["with"]["repository"] == "wgross19/gbrain-aio"
    assert re.fullmatch("[a-f0-9]{40}", checkout[1]["with"]["ref"])
    commands = [s["run"] for s in job["steps"] if "run" in s]
    assert commands == [
        "bash .github/scripts/public-container-reads.sh",
        "docker build -t gbrain-replay:local -t restore:local app",
        "python3 infra/runtime/gbrain_config.py",
        "python3 infra/runtime/stateful.py",
        "bash infra/runtime/gbrain-history.sh",
    ]


def test_use_matching_wrapper_for_all_saved_layouts(trial):
    def ref(name, job):
        return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())["jobs"][
            job
        ]

    history = ref("gbrain-history.yml", "upgrade")
    saved = ref("migration-replay.yml", "replay")["strategy"]["matrix"]["include"]
    assert history["steps"][1]["with"]["ref"] == next(
        s["sha"] for s in saved if s["app"] == "gbrain-aio"
    )
    # Both native archive jobs run this same script against the downloaded image.
    # Its ownership protocol and status evidence belong to the selected wrapper.
    assert history["steps"][1]["with"]["ref"] == FIXTURES["gbrain-aio"][0]
    assert TRIAL["gbrain-aio"] == FIXTURES["gbrain-aio"][0]
    prior = (RUNTIME / "gbrain-history.sh").read_text()
    assert set(trial.HISTORICAL) == {"amd64", "arm64"}
    assert all(
        re.fullmatch("[0-9a-f]{64}", pin) and pin in prior
        for pin in trial.HISTORICAL.values()
    )


@pytest.mark.parametrize("errors", [1, 2, 3])
def test_retry_only_transient_inspection(trial, monkeypatch, errors):
    import subprocess

    import stateful

    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        failed = len(calls) <= errors
        return subprocess.CompletedProcess(
            argv,
            int(failed),
            "" if failed else '{"fresh":true}',
            "writer_admin_state_changed" if failed else "",
        )

    monkeypatch.setattr(stateful.subprocess, "run", run)
    monkeypatch.setattr(trial.time, "sleep", lambda seconds: None)
    if errors == 3:
        with pytest.raises(trial.WriterStatusChanged):
            trial.writer_snapshot("fixture", "my-brain")
    else:
        assert trial.writer_snapshot("fixture", "my-brain") == {"fresh": True}
    assert len(calls) == min(errors + 1, 3)
    assert all(
        c[-5:] == ["sources", "writer", "status", "my-brain", "--json"] for c in calls
    )
    calls.clear()
    with pytest.raises(RuntimeError) as exc:
        trial.gcli("fixture", "sources", "writer", "transfer", "my-brain", "--json")
    assert len(calls) == 1 and not isinstance(exc.value, trial.WriterStatusChanged)


def test_no_retry_on_other_inspection_failures(trial, monkeypatch):
    calls = []

    def fail(*args):
        calls.append(args)
        raise RuntimeError("locked")

    monkeypatch.setattr(trial, "gcli", fail)
    with pytest.raises(RuntimeError, match="locked"):
        trial.writer_snapshot("fixture", "brain")
    assert len(calls) == 1


def test_named_client_keeps_its_scope(trial, monkeypatch):
    calls = []

    def register(*args):
        calls.append(args)
        return "Client ID: temporary\nClient Secret: ephemeral"

    monkeypatch.setattr(trial, "gcli", register)
    assert trial.client("fixture", "my-brain") == ["temporary", "ephemeral"]
    (args,) = calls
    assert args[args.index("--source") + 1] == "my-brain"


def test_historical_recreation_checks_source_and_configuration():
    script = (RUNTIME / "gbrain-history.sh").read_text()
    assert script.count('start "$candidate"\n  verify_identity') == 2
    assert 'old_identity="$(identity)"' in script
    assert "sources.default" in script and "unregistered_mount" in script
    assert "test ! -e /run/gbrain-aio/ready" in script
    assert script.count("original_file original history") == 2
    assert "original_file retained after" in script and "cmp -" in script


@pytest.mark.parametrize(
    ("env", "host"), [("self-hosted", ""), ("github-hosted", "tcp://remote")]
)
def test_never_test_a_user_daemon(trial, monkeypatch, env, host):
    monkeypatch.setenv("RUNNER_ENVIRONMENT", env)
    monkeypatch.setenv("DOCKER_HOST", host)
    monkeypatch.setattr(
        trial, "docker", lambda *a: pytest.fail("Touched external daemon")
    )
    with pytest.raises(RuntimeError, match="isolated"):
        trial.main()


@pytest.mark.parametrize(
    "state",
    ["index_incomplete", "recovery_required", "unregistered_mount", "wrong_binding"],
)
def test_first_status_refuses_partial_setup(trial, monkeypatch, state):
    payload = {"source": "default", "state": state}
    if state == "wrong_binding":
        payload = {"source": "secondary", "state": "indexed"}
    monkeypatch.setattr(trial, "docker", lambda *a: json.dumps(payload))
    with pytest.raises(RuntimeError):
        trial.first_status("fixture", "indexed")


def test_preview_acceptance_is_for_the_named_source_only(trial, monkeypatch):
    payload = {"state": "awaiting_import", "source": "brain"}
    monkeypatch.setattr(trial, "docker", lambda *a: json.dumps(payload))
    assert trial.first_status("fixture", "awaiting_import", "brain") == payload
    with pytest.raises(RuntimeError, match="Unexpected"):
        trial.first_status("fixture", "awaiting_import")


def test_no_service_ports_and_no_real_provider(trial, monkeypatch):
    calls = []
    monkeypatch.setattr(trial, "docker", lambda *a: calls.append(a))
    monkeypatch.setattr(trial, "wait_ready", lambda *a: None)
    with trial.boot("immutable", {"/source/brain": "volume"}, {}, True):
        pass
    run, provider, stop, remove = calls
    assert (
        run[run.index("--network") + 1] == "none"
        and "-p" not in run
        and "-P" not in run
    )
    assert "OLLAMA_BASE_URL=http://127.0.0.1:11434" in run
    assert provider[:4] == ("exec", "-d", "--user", "99:100")
    compile(provider[-1], "fixture", "exec")
    assert 'HTTPServer(("127.0.0.1",11434)' in provider[-1]
    assert stop[0] == "stop" and remove[0] == "rm"
