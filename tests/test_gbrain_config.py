"""The native GBrain rehearsal must use disposable data with no publishing access."""

import importlib.util
import json
import re
import subprocess
import sys
from contextlib import nullcontext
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
    for owner in (
        "postgres:postgres /data/aio/data/postgres",
        "gbrain:users /data/aio/gbrain-home",
        "99:100 /source/brain",
    ):
        assert (
            script.index("Target not empty")
            < script.index("cp -a brain/.")
            < script.index("chown -R --no-dereference " + owner)
        )
    assert script.count("chown ") == 3 and "chown -R /input" not in script
    assert "/PG_VERSION)" in script and "/.gbrain/config.json)" in script
    assert "99:100:600" in script
    assert stateful.LEGACY_BACKUP + "  $helper" in script
    assert script.index('if "$legacy";') < script.index("chown -R")
    assert script.index("13579:13680:640") < script.index("cp -a postgres")
    assert script.count("13579:13680:640") == 2


def test_gbrain_pre_install_stage_proof(trial, monkeypatch):
    import stateful

    calls = []

    def docker(*args):
        calls.append(args)
        return "different"

    monkeypatch.setattr(stateful, "docker", docker)
    stateful.stage_identity("fixture", "20261215T120000Z-manual")
    check, proof = calls
    assert check[2] == "sha256sum"
    assert proof[2:5] == ("python3", "-IB", "-c")
    script = proof[5]
    compile(script, "staged-attributes", "exec")
    assert 'observed == doc["attributes"]' in script and 'doc["schema"] == 2' in script
    assert "13579,13680,0o640" in script and "chown" not in script
    with pytest.raises(RuntimeError, match="point"):
        stateful.stage_identity("fixture", "../elsewhere")


@pytest.mark.parametrize(
    "fault", [None, "origin", "missing", "id", "readable", "mode_ok"]
)
def test_preserve_hidden_native_keyring(trial, monkeypatch, fault):
    import stateful

    key = {"id": "b" * 16, "readable": True, "mode_ok": True}
    report = {"current": key["id"], "origin": "keyring", "keys": [key], "missing": []}
    if fault in ("origin", "missing"):
        report[fault] = "other"
    elif fault:
        key[fault] = False
    monkeypatch.setattr(stateful, "gcli", lambda *args: json.dumps(report))
    calls = []

    def docker(*args):
        calls.append(args)
        return "only fingerprints"

    monkeypatch.setattr(stateful, "docker", docker)
    if fault:
        with pytest.raises(RuntimeError, match="Unreadable"):
            stateful.keyring_identity("copy")
        assert not calls
        return
    before = stateful.keyring_identity("seed", seed=True)
    assert stateful.keyring_identity("copy") == before == "only fingerprints"
    create, original, copy = calls
    assert create[1] == "seed" and "currentKey({create:true})" in create[-1]
    for args in (original, copy):
        assert args[-1].endswith("/.gbrain/secret-store/keys/current")
        assert args[-2].endswith("/" + key["id"] + ".key")
        assert "99:100:600" in args[-4] and "sha256sum" in args[-4]


def test_snapshot_gate_checks_real_marker_transitions(trial, tmp_path):
    import stateful

    lib = tmp_path / "lib"
    home = tmp_path / "home"
    lib.mkdir()
    home.mkdir()

    def probe(*mode):
        return subprocess.run(
            ["sh", "-ec", stateful.FIRST_BOOT_RECEIPT, "_", str(lib), str(home), *mode],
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
    (home / "graph-backfill.done").unlink()
    assert probe() == "" and probe("empty") == data
    (home / "need-graph-backfill").touch()
    assert probe("empty") == ""
    (home / "need-graph-backfill").unlink()
    (home / "last-doctor.json").write_text("")
    assert probe("empty") == ""


def test_snapshot_waits_for_offline_source(trial, monkeypatch):
    import stateful

    script = "/usr/local/lib/gbrain_setup.py"
    states = iter(
        [
            "",
            "",
            '{"state":"waiting_for_ollama","source":"brain"}',
            trial.ORIGINAL_SETUP + "  " + script,
        ]
    )
    pauses = []
    monkeypatch.setattr(stateful, "docker", lambda *args: next(states))
    monkeypatch.setattr(stateful.time, "sleep", pauses.append)
    stateful.wait_for_snapshot_source("fixture", "identity")
    assert pauses == [2, 2]
    monkeypatch.setattr(stateful, "docker", lambda *args: "legacy")
    with pytest.raises(RuntimeError, match="Unrecognized GBrain wrapper"):
        stateful.wait_for_snapshot_source("unknown", "identity")
    previous = iter(
        [
            "legacy",
            "51b39cefc7806fce3d3b10195553fc264b63e2babc491f8b6a7f3c988fdbca19  /usr/local/bin/gbrain-first-sync-post",
        ]
    )
    monkeypatch.setattr(stateful, "docker", lambda *args: next(previous))
    stateful.wait_for_snapshot_source("old", "identity")
    assert pauses == [2, 2]
    monkeypatch.setattr(stateful, "docker", lambda *args: "")
    with pytest.raises(RuntimeError, match="did not settle"):
        stateful.wait_for_snapshot_source("timeout", "identity")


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
        stateful.wait_for_snapshot_source("fixture", "identity")


@pytest.mark.parametrize(
    "paths, home",
    [({"/data/aio"}, "/data/aio/gbrain-home"), ({"/my-brain"}, "/var/lib/gbrain")],
)
def test_complete_keyword_seed_before_saved_mount_replay(
    trial, monkeypatch, paths, home
):
    import migration_replay as replay

    responses = iter(["", '{"state":"keyword_only","source":"default"}', ""])
    checks = []

    def docker(*args):
        checks.append(args)
        return next(responses)

    monkeypatch.setattr(replay, "docker", docker)
    monkeypatch.setattr(replay.time, "sleep", lambda _: None)
    replay.wait_for_saved_source("fixture", paths)
    assert checks[0] == checks[1]
    assert checks[0][-2:] == (home + "/.gbrain", "empty")
    assert "need-graph-backfill" in checks[0][4]
    assert checks[2][-1] == home + "/.gbrain/need-first-sync"
    assert 'test ! -L "$1"' in checks[2][4]
    for bad in (
        "",
        "legacy",
        '{"state":"waiting_for_ollama","source":"default"}',
        '{"state":"keyword_only","source":"wrong"}',
    ):
        monkeypatch.setattr(replay, "docker", lambda *args, bad=bad: bad)
        with pytest.raises(RuntimeError, match="saved layout"):
            replay.wait_for_saved_source("fixture", paths)


@pytest.mark.parametrize("settles", [False, True])
def test_881_history_requires_first_boot_before_seeding(trial, monkeypatch, settles):
    import migration_replay as replay

    script = (RUNTIME / "gbrain-history.sh").read_text()
    before, rest = script.split("    verify_vector seed", 1)
    guard = before.split('    test "$(schema)" = "$initial_schema"\n')[-1]
    assert (
        'if [[ "$initial_schema" == 358 || "$initial_schema" == 362 ]]; then' in guard
    )
    assert "wait_for_upgrade(sys.argv[1])" in rest.split('  start "$candidate"')[0]
    assert 'wait_for_saved_source(sys.argv[1], {"/data/aio"})' in guard
    receipt = '{"state":"keyword_only","source":"default"}'
    replies = iter(["", "", receipt, ""] if settles else [])
    calls = []

    def docker(*args):
        assert args[:2] == ("exec", "fixture")
        calls.append(args)
        return next(replies, "")

    monkeypatch.setattr(replay, "docker", docker)
    monkeypatch.setattr(replay.time, "sleep", lambda _: None)
    if settles:
        replay.wait_for_saved_source("fixture", {"/data/aio"})
        assert calls[2][-2:] == ("/data/aio/gbrain-home/.gbrain", "empty")
        assert calls[3][-1] == "/data/aio/gbrain-home/.gbrain/need-first-sync"
    else:
        with pytest.raises(RuntimeError, match="did not settle"):
            replay.wait_for_saved_source("fixture", {"/data/aio"})
        assert len(calls) == 100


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


def test_history_reuses_issued_read_only_credentials(trial, monkeypatch):
    def register(*args):
        assert args[3] == "history-reader"
        assert args[args.index("--source") + 1] == "default"
        assert args[args.index("--scopes") + 1] == "read"
        return "Client ID: reader\nClient Secret: ephemeral"

    requests = []

    def request(name, url, doc, *, token=None, form=False):
        if url.endswith("/token"):
            assert form and doc == {
                "grant_type": "client_credentials",
                "scope": "read",
                "client_id": "reader",
                "client_secret": "ephemeral",
            }
            requests.append(name)
            return 200, json.dumps({"access_token": "synthetic"})
        if not token:
            return 401, ""
        assert token == "synthetic" and url.endswith("/mcp")
        if doc["method"] == "initialize":
            return 200, json.dumps(
                {"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {"tools": {}}}}
            )
        assert doc["method"] == "notifications/initialized"
        return 204, ""

    monkeypatch.setattr(trial, "gcli", register)
    monkeypatch.setattr(trial, "request", request)
    grant = trial.client("old", read_only=True)
    for name in ("old", "upgrade", "replacement"):
        trial.connect(name, grant, read_only=True)
    assert requests == ["old", "upgrade", "replacement"]


def test_historical_recreation_checks_source_and_configuration(trial):
    script = (RUNTIME / "gbrain-history.sh").read_text()
    assert script.count('start "$candidate"\n  verify_identity') == 2
    assert 'old_identity="$(identity)"' in script
    assert "sources.default" in script and "unregistered_mount" in script
    assert "test ! -e /run/gbrain-aio/ready" in script
    assert script.count("original_file original history") == 3
    assert "original_file retained after" in script and "cmp -" in script
    assert '[[ "$arch" == amd64 && "$preflight" != "$original" ]]' in script
    assert trial.ORIGINAL_SETUP in script
    assert script.index("fresh_copy prepare") < script.index('start "$candidate"')
    assert script.index('archive interrupt "$migrated"') < script.index(
        "fresh_copy restore"
    )
    restore = script.split("fresh_copy restore")[1]
    assert (
        restore.count('start "$source_image"') == 2
        and 'start "$candidate"' not in restore
    )
    assert "verify_recovered 301" in restore and "verify_recovered 605" in restore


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


@pytest.mark.parametrize(
    "fault", [None, "claimed", "empty", "kind", "digest", "already-open"]
)
def test_no_registration_before_review_and_consent(trial, monkeypatch, fault):
    import stateful

    calls = []

    def docker(*args):
        calls.append(args)
        if "psql" in args:
            return "0|1" if fault == "claimed" else "0|0"
        if "--review-import" in args:
            return json.dumps(
                {
                    "kind": "git" if fault == "kind" else "plain",
                    "files": 1,
                    "bytes": 0 if fault == "empty" else 9,
                    "sha256": "bad" if fault == "digest" else "a" * 64,
                }
            )

    monkeypatch.setattr(stateful, "docker", docker)
    monkeypatch.setattr(
        stateful, "request", lambda *args: (200 if fault == "already-open" else 503, "")
    )
    if fault:
        with pytest.raises(RuntimeError):
            stateful.review_import("fixture", "plain")
        assert all("--accept-import" not in args for args in calls)
        return
    stateful.accept_import("fixture", stateful.review_import("fixture", "plain"))
    assert (
        "exec",
        "fixture",
        stateful.FIRST_BOOT,
        "--accept-import",
        "a" * 64,
    ) in calls
    assert sum("psql" in args for args in calls) == 2


@pytest.mark.parametrize("fault", [None, "changed", "pending", "skipped", 1, 2, 3])
def test_synthetic_git_source_requires_stable_inventory_and_restart(
    trial, monkeypatch, fault
):
    import stateful

    calls = []
    identity = "a" * 40 + " " + "b" * 64

    def docker(*args):
        calls.append(args)
        if stateful.FIRST_BOOT_RECEIPT in args:
            if fault != "skipped" and (
                fault == "pending" or not any(a[0] == "restart" for a in calls)
            ):
                return "review"
            return '{"state":"waiting_for_ollama","source":"brain"}'
        if stateful.GIT_INVENTORY in args:
            return "changed" if calls.count(args) == fault else identity
        return ""

    data = iter([1, 2 if fault == "changed" else 1])
    monkeypatch.setattr(stateful, "docker", docker)
    monkeypatch.setattr(stateful, "review_import", lambda name, kind: next(data))
    monkeypatch.setattr(
        stateful, "accept_import", lambda name, info: calls.append(("accepted", info))
    )
    monkeypatch.setattr(stateful, "wait_ready", lambda name, app: None)
    if fault:
        with pytest.raises(RuntimeError):
            stateful.wait_for_snapshot_source("generated", identity)
    else:
        stateful.wait_for_snapshot_source("generated", identity)
        assert "merge-base" in calls[-1] and "--is-ancestor" in calls[-1]
        assert identity.split()[0] in calls[-1]
    assert calls.count(("accepted", 1)) == int(fault in (None, "pending", 3))
    assert sum(args[0] == "restart" for args in calls) == int(
        fault in (None, "pending")
    )


def test_import_inventory_covers_ignored_files_git_metadata_and_modes(trial, tmp_path):
    import stateful

    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    note = tmp_path / "welcome.md"
    note.write_text("# Welcome\n")
    subprocess.run(["git", "add", "welcome.md"], cwd=tmp_path, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=fixture@invalid.local",
            "-c",
            "user.name=fixture",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-qm",
            "fixture",
        ],
        cwd=tmp_path,
        check=True,
    )
    code = stateful.GIT_INVENTORY.replace('Path("/source/brain")', 'Path(".")')

    def observe():
        return subprocess.check_output(
            [sys.executable, "-IB", "-c", code], text=True, cwd=tmp_path
        ).strip()

    seen = [observe()]
    assert observe() == seen[0]
    (tmp_path / ".git/info/exclude").write_text("*.ignored\n")
    seen.append(observe())
    (tmp_path / ".hidden.ignored").write_bytes(b"original")
    seen.append(observe())
    note.chmod(0o400)
    seen.append(observe())
    heads, digests = zip(*(item.split() for item in seen), strict=True)
    assert len(set(heads)) == 1 and len(set(digests)) == len(seen)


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


@pytest.mark.parametrize("fault", [None, "stale", "revision", "disk", "recreated"])
def test_same_page_create_edit_and_recreate(trial, monkeypatch, fault):
    requests = set()
    current, revision = "", 0

    def call(n, op, **params):
        nonlocal current, revision
        assert params["source_id"] == "my-brain" and params["slug"] == "trial-before"
        if op == "get_page":
            assert params["include_content"] is True
            body = {"content": current, "revision": str(revision)}
        else:
            assert op == "put_page"
            assert params["request_id"] not in requests
            requests.add(params["request_id"])
            if revision and params["expected_revision"] != str(revision):
                body = {"write_error": "revision_conflict"}
                if fault == "stale":
                    current = params["content"]
            else:
                assert ("expected_revision" in params) == bool(revision)
                current = params["content"]
                if not revision or fault != "revision":
                    revision += 1
                body = {"status": "ok"}
        return {"content": [{"text": json.dumps(body)}]}

    def disk(op, name, tool, path):
        assert (op, tool, path) == ("exec", "cat", "/source/brain/trial-before.md")
        return "corrupt" if fault == "disk" else current

    monkeypatch.setattr(trial, "docker", disk)

    def run():
        nonlocal current
        for phase in ("before", "after", "again"):
            if fault == "recreated" and phase == "after":
                current = "old copy"
            trial.edit_known_page(phase, call, phase, "my-brain")

    if fault:
        with pytest.raises(RuntimeError):
            run()
    else:
        run()
        assert revision == 4 and len(requests) == 7


@pytest.mark.parametrize(
    "leak",
    [None, "/", "/mcp", "/token", "/health", "/.well-known/oauth-authorization-server"],
)
def test_import_allows_health_get_only(trial, monkeypatch, leak):
    def request(name, url, body=None, **kwargs):
        route = url.removeprefix(trial.ORIGIN)
        if route == "/health" and body is None:
            return 200, ""
        if route == "/token":
            assert kwargs["form"] and body["grant_type"] == "client_credentials"
        return (200 if route == leak else 503), ""

    calls = []
    monkeypatch.setattr(trial, "request", request)
    monkeypatch.setattr(trial, "docker", lambda *args: calls.append(args))
    if leak:
        with pytest.raises(RuntimeError, match="Client API"):
            trial.check_import_pause("held", False)
    else:
        trial.check_import_pause("held", False)
    assert calls == [("exec", "held", "test", "-f", "/run/gbrain-aio/awaiting-import")]


@pytest.mark.parametrize(
    "original,matching", [(True, True), (False, True), (True, False)]
)
def test_legacy_diagnostic_only_for_matching_file(
    trial, monkeypatch, original, matching
):
    def request(name, url, *args, **kwargs):
        return (200 if url.endswith("/health") else 401), ""

    def docker(op, name, tool, *args):
        if tool == "sha256sum" and matching:
            return trial.ORIGINAL_SETUP + "  " + args[-1]
        return ""

    monkeypatch.setattr(trial, "request", request)
    monkeypatch.setattr(trial, "docker", docker)
    if original and matching:
        trial.check_import_pause("held", original)
    else:
        with pytest.raises(RuntimeError, match="Client API"):
            trial.check_import_pause("held", original)


@pytest.mark.parametrize(
    "fault",
    [None, "original", "platform", "app", "config", "revision", "retag", "no input"],
)
def test_verified_native_config_used_for_every_archive_phase(
    trial, monkeypatch, tmp_path, fault
):
    import migration_replay

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setenv("APP", trial.GBRAIN)
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr(trial.platform, "machine", lambda: "x86_64")
    config = "sha256:" + "a" * 64
    facts = {
        "app": trial.GBRAIN,
        "platform": "linux/amd64",
        "config": config,
        "revision": "b" * 40,
    }
    if fault == "original":
        facts["revision"] = trial.ORIGINAL_WRAPPER
    elif fault in facts:
        facts[fault] = "different"
    Path("candidate.json").write_text(json.dumps(facts))
    calls = []

    def docker(*args):
        assert args[:3] == ("image", "inspect", "-f")
        return config if args[3] == "{{.Id}}" else "amd64"

    monkeypatch.setattr(trial, "docker", docker)
    for phase in ("exercise", "legacy", "plain_import", "manual_provider"):
        monkeypatch.setattr(
            trial,
            phase,
            lambda image, *args, phase=phase, **kw: calls.append((phase, image, kw)),
        )
    monkeypatch.setattr(
        migration_replay,
        "gbrain",
        lambda arch, image: calls.append((arch, image, {})),
    )
    monkeypatch.setattr(
        trial,
        "unsupported_schema",
        lambda image, stack, rev: calls.append((rev, image, {})),
    )
    if fault in (None, "original"):
        trial.main(config)
        assert calls[:3] == [
            ("exercise", config, {}),
            ("legacy", config, {"allow_original": fault == "original"}),
            ("plain_import", config, {"allow_original": fault == "original"}),
        ]
        if fault == "original":
            assert calls[3:] == [("amd64", config, {})]
        else:
            assert calls[3:] == [
                ("manual_provider", config, {"keyword": True}),
                ("manual_provider", config, {"keyword": False}),
                ("amd64", config, {}),
                (293, config, {}),
                (295, config, {}),
                (330, config, {}),
                (342, config, {}),
                (99999, config, {}),
            ]
    else:
        with pytest.raises(RuntimeError):
            trial.main({"no input": None, "retag": "other"}.get(fault, config))
        assert not calls


@pytest.mark.parametrize("name", ["candidate-rehearsal.yml", "qualified-build.yml"])
def test_native_probes_are_on_both_archive_paths(name):
    doc = yaml.safe_load((ROOT / ".github/workflows" / name).read_text())
    steps = doc["jobs"]["qualify"]["steps"]
    (step,) = [
        s for s in steps if "bash infra/runtime/gbrain-history.sh" in s.get("run", "")
    ]
    assert step["env"]["APP"] == "${{ matrix.app }}"
    script = (RUNTIME / "gbrain-history.sh").read_text()
    assert 'python3 infra/runtime/gbrain_config.py "$candidate"' in script
    assert "DOCKER_CONTEXT" in script and "DOCKER_HOST" in script


@pytest.mark.parametrize("keyword", [True, False])
def test_no_paid_call_through_recreation(trial, monkeypatch, keyword):
    import migration_replay

    calls = []

    def boot(image, paths, env, *, online):
        assert image == "verified" and online and paths == {"storage": "generated"}
        assert env["AIO_BACKGROUND_TASKS"] == "false"
        assert env["EMBEDDING_MODEL"] == ("none" if keyword else "")
        assert len(env["OLLAMA_API_KEY"]) == 48
        calls.append("boot")
        return nullcontext("synthetic")

    def docker(*args):
        assert "/tmp/fixture-listening" in args[-1]
        assert "test ! -e /tmp/fixture-request" in args[-1]
        assert "test ! -e /data/aio/gbrain-home/.gbrain/need-first-sync" in args[-1]
        calls.append("no calls")

    monkeypatch.setattr(trial, "volumes", lambda *args: {"storage": "generated"})
    monkeypatch.setattr(trial, "boot", boot)
    monkeypatch.setattr(trial, "docker", docker)
    monkeypatch.setattr(trial, "first_status", lambda _, state: calls.append(state))
    monkeypatch.setattr(
        migration_replay,
        "wait_for_saved_source",
        lambda name, paths, state: calls.append("settled " + state),
    )
    monkeypatch.setattr(trial, "source_identity", lambda _: "same")
    trial.manual_provider("verified", None, keyword=keyword)
    state = "keyword_only" if keyword else "manual_embeddings"
    assert calls == ["boot", state, "settled " + state, "no calls"] * 2


@pytest.mark.parametrize("fault", [None, "exposed", "no marker", "stopped", "unknown"])
def test_refusal_needs_a_specific_marker_and_closed_clients(
    trial, monkeypatch, fault, capsys
):
    import stateful

    def fake(cmd, **kwargs):
        assert cmd == ["docker", "logs", "--tail", "300", "fixture"]
        assert kwargs["capture_output"]
        error = (
            b"other failure" if fault == "no marker" else b"Unsupported GBrain schema"
        )
        return subprocess.CompletedProcess(cmd, 0, b"private test detail", error)

    probes = []

    def docker(*args):
        if args[0] == "inspect":
            if fault == "unknown":
                return ""
            return "false" if fault in ("no marker", "stopped") else "true"
        assert args == (
            "exec",
            "fixture",
            "sh",
            "-ec",
            stateful.GBRAIN_HELD,
            "_",
            stateful.CERT,
            stateful.ORIGIN,
        )
        probes.append(True)
        if fault == "exposed":
            raise RuntimeError("Held state exposed HTTP")

    monkeypatch.setattr(stateful.subprocess, "run", fake)
    monkeypatch.setattr(stateful, "docker", docker)
    if fault in ("exposed", "no marker", "unknown"):
        with pytest.raises(RuntimeError):
            trial.gbrain_refusal("fixture", "Unsupported GBrain schema")
    else:
        trial.gbrain_refusal("fixture", "Unsupported GBrain schema")
    assert bool(probes) == (fault in (None, "exposed"))
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "503",
        "closed",
        "auth",
        "health",
        "token",
        "mcp",
        "direct",
        "timeout",
        "tls",
        "command",
        "clients-ready",
        "ready",
        "verified",
        "scheduled",
    ],
)
def test_live_hold_probe_rejects_open_ports_and_transport_errors(
    trial, tmp_path, fault
):
    import stateful

    probe = stateful.GBRAIN_HELD.replace("/run/", "./")
    if fault in ("ready", "verified", "scheduled"):
        (tmp_path / "gbrain-aio").mkdir()
        (tmp_path / "gbrain-aio" / fault).touch()
    if fault == "clients-ready":
        (tmp_path / "gbrain-aio-clients-ready").symlink_to("missing")
    stub = r"""
    curl() {
        for url do :; done
        if test "$fault" = closed; then echo 000; return 7; fi
        case "$url" in
          http://*/health)
            if test "$fault" = direct; then echo 200; else echo 000; return 7; fi ;;
          https://*/health)
            case "$fault" in
              timeout) echo 000; return 28 ;;
              tls) echo 000; return 60 ;;
              command) return 127 ;;
              health) echo 200 ;;
              503) echo 503 ;;
              *) echo 502 ;;
            esac ;;
          https://*/mcp|https://*/token)
            case "$fault" in
              auth) echo 401 ;;
              "${url##*/}") echo 200 ;;
              *) echo 503 ;;
            esac ;;
          *) exit 99 ;;
        esac
    }
    """
    rc = subprocess.run(
        ["sh", "-ec", stub + probe, "_", "fixture", stateful.ORIGIN],
        cwd=tmp_path,
        env={"fault": fault or ""},
        check=False,
        capture_output=True,
    ).returncode
    assert (rc == 0) == (fault in (None, "503", "closed"))


@pytest.mark.parametrize("version", [294, 354, 293.0, "293", None])
def test_refuses_arbitrary_or_supported_schema_mutation(trial, version, monkeypatch):
    monkeypatch.setattr(trial, "volumes", lambda *args: pytest.fail("Created storage"))
    with pytest.raises(RuntimeError, match="Invalid test schema"):
        trial.unsupported_schema("fixture", None, version)


def test_history_validates_native_schema_and_gbrain_database():
    script = (RUNTIME / "gbrain-history.sh").read_text()
    for revision in (294, 331, 343, 358, 362):
        assert f"initial_schema={revision}" in script
    assert "apply-migrations --list --json --require-db" in script
    assert ".schemaVer == $actual and .latest == $actual" in script
    assert 'psql -AtqX -d gbrain -v ON_ERROR_STOP=1 -c "$1"' in script
    assert 'test "$(schema)" = "$initial_schema"' in script
    assert "client_secret_hash,scope,source_id,federated_read" in script
    assert script.count("verify_grant\n") == 3
    assert script.count("verify_vector seed") == 1
    assert script.count("verify_vector check") == 2
    assert "installed == sys.argv[3]" in script
    assert "read_only=True" in script and "HTTPS startup took" in script


@pytest.mark.parametrize("name", ["gbrain", "restore-bad", "a" * 64])
def test_no_vectors_outside_fixture(trial, monkeypatch, name):
    import stateful

    def docker(*args):
        assert args == ("inspect", "-f", "{{.Name}}", name)
        return "/unrelated"

    monkeypatch.setattr(stateful, "docker", docker)
    with pytest.raises(RuntimeError, match="Expected disposable"):
        stateful.vector_identity(name, seed=True)


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "missing",
        "data",
        "invalid",
        "unfiltered",
        "both_seq",
        "unused",
        "bad_index",
        "exact_mismatch",
    ],
)
def test_gbrain_vectors_must_match_filtered_exact_scan(trial, monkeypatch, fault):
    import stateful

    statements = []

    def docker(*args):
        if args[0] == "inspect":
            return "/replay-" + "c" * 24
        assert args[-4:-1] == ("-d", "gbrain", "-c")
        sql = args[-1]
        statements.append(sql)
        assert "ALTER EXTENSION" not in sql and "REINDEX" not in sql
        if "CREATE SCHEMA" in sql:
            assert (
                "vector(768)" in sql
                and "USING hnsw (embedding vector_cosine_ops)" in sql
            )
            return ""
        if "pg_available_extensions" in sql:
            assert "indisvalid" in sql and "indisready" in sql and "indislive" in sql
            return {
                "missing": "|1.0.0|64|64|0",
                "data": "0.8.7|1.0.0|64|63|0",
                "invalid": "0.8.7|1.0.0|64|64|1",
            }.get(fault, "0.8.7|1.0.0|64|64|0")
        assert "BEGIN READ ONLY" in sql and sql.count(stateful.VECTOR_QUERY) == 2
        assert "EXPLAIN (ANALYZE, FORMAT JSON" in sql
        indexed = "enable_seqscan=off" in sql
        scan = {"Node Type": "Seq Scan", "Actual Loops": 1, "Relation Name": "samples"}
        if indexed and fault != "both_seq":
            scan.update({"Node Type": "Index Scan", "Index Name": "probe_cosine"})
            if fault == "unused":
                scan["Actual Loops"] = 0
            if fault == "bad_index":
                scan["Index Name"] = "unexpected"
        plan = [{"Plan": {"Node Type": "Limit", "Plans": [scan]}}]
        leaked = (fault == "unfiltered" and indexed) or (
            fault == "exact_mismatch" and not indexed
        )
        return json.dumps(plan, indent=2) + ("\n{0,1,3,5}" if leaked else "\n{1,3,5,7}")

    monkeypatch.setattr(stateful, "docker", docker)
    if fault:
        with pytest.raises(RuntimeError, match="pgvector"):
            stateful.vector_identity("restore-" + "b" * 24)
        assert not any("CREATE SCHEMA" in s for s in statements)
        return
    for name, seed in (("history-" + "a" * 20, True), ("c" * 64, False)):
        assert stateful.vector_identity(name, seed=seed) == "0.8.7"
    assert sum("CREATE SCHEMA" in s for s in statements) == 1
    assert sum("enable_seqscan=off" in s for s in statements) == 2
    assert sum("enable_indexscan=off" in s for s in statements) == 2


@pytest.mark.parametrize(
    "marker", ["need-first-sync", "need-first-doctor", "need-graph-backfill"]
)
def test_preserves_old_import_receipts(trial, marker, tmp_path):
    probe = trial.FIRST_WORK.replace("cd /data/aio/gbrain-home/.gbrain", "cd .")

    def inspect():
        return subprocess.run(
            ["sh", "-ec", probe],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )

    assert inspect().returncode == 0
    path = tmp_path / marker
    path.touch()
    assert inspect().returncode and path.exists()
    path.write_text("unexpected")
    assert inspect().returncode and path.read_text() == "unexpected"
    path.unlink()
    path.symlink_to("missing")
    assert inspect().returncode and path.is_symlink()


@pytest.mark.parametrize("states", ["tftt", "f" * 40, "t", "error"])
def test_upgrade_waits_for_stable_native_quiescence(trial, monkeypatch, states):
    import migration_replay

    calls = []
    replies = iter(states)

    def query(name, sql, db):
        assert (name, db) == ("fixture", "gbrain")
        assert sql.strip().startswith("BEGIN READ ONLY;") and sql.strip().endswith(
            "ROLLBACK;"
        )
        assert sql.count("NOT EXISTS") == 6 and "withdrawal_mirror_failed" in sql
        return next(replies, "")

    monkeypatch.setattr(migration_replay, "query", query)
    monkeypatch.setattr(trial, "docker", lambda *args: calls.append(args))
    monkeypatch.setattr(trial.time, "sleep", lambda delay: None)
    if states.endswith("tt"):
        trial.wait_for_upgrade("fixture")
        assert calls == [("exec", "fixture", "sh", "-ec", trial.FIRST_WORK)] * 4
    else:
        with pytest.raises(RuntimeError, match="still pending|Unknown"):
            trial.wait_for_upgrade("fixture")
        assert len(calls) <= 40


@pytest.mark.parametrize("fault", [None, "version", "schema", "type", "mode"])
def test_upgraded_runtime_receipt_matches_bundled_code_and_database(
    trial, monkeypatch, fault
):
    import migration_replay

    def docker(*args):
        if "-ec" in args:
            if fault == "mode":
                raise RuntimeError("ownership")
            return ""
        if args[-1] == "/opt/gbrain/VERSION":
            return "0.60.862.0"
        assert args[-1] == trial.HOME + "/.gbrain/aio-runtime.json"
        return json.dumps(
            {
                "native": "0.60.857.0" if fault == "version" else "0.60.862.0",
                "schema": {"schema": 354, "type": 355.0}.get(fault, 355),
            }
        )

    monkeypatch.setattr(trial, "docker", docker)
    monkeypatch.setattr(migration_replay, "query", lambda *args: "355")
    if fault:
        with pytest.raises(RuntimeError, match="receipt|ownership"):
            trial.verify_runtime("fixture")
    else:
        trial.verify_runtime("fixture")


@pytest.mark.parametrize(
    "fault", [None, "legacy", "missing", "mismatch", "hold", "not-ready"]
)
def test_seed_never_repairs_candidate_setup(trial, tmp_path, monkeypatch, fault):
    import stateful

    old = fault == "legacy"
    parent = tmp_path / ".gbrain-owner-fixture.json"
    parent.write_text("native")
    saved = tmp_path / "saved"
    if fault not in ("legacy", "missing"):
        saved.write_text("changed" if fault == "mismatch" else "native")
    for marker in ("ready", "source", "clients-ready"):
        (tmp_path / marker).write_text("brain" if fault != "not-ready" else "wrong")
    if fault == "hold":
        (tmp_path / "awaiting-import").touch()
    writes = []

    def docker(*args, **kwargs):
        if "sha256sum" in args:
            return (stateful.LEGACY_BACKUP if old else "e" * 64) + "  " + args[-1]
        if "-ec" in args:
            script = args[args.index("-ec") + 1]
            for path, name in [
                ("/run/gbrain-aio-clients-ready", "./clients-ready"),
                ("/run/gbrain-aio", "."),
                ("/source/", "./"),
                (
                    trial.HOME + "/.gbrain/persistence/source-parent-reservation.json",
                    "./saved",
                ),
            ]:
                script = script.replace(path, name)
            result = subprocess.run(
                ["sh", "-ec", script, "_", args[-1]],
                cwd=tmp_path,
                capture_output=True,
                check=False,
            )
            if result.returncode:
                raise RuntimeError("guard")
            return ""
        assert old and ("chown" in args or stateful.FIRST_BOOT in args)

    monkeypatch.setattr(stateful, "docker", docker)
    monkeypatch.setattr(stateful, "write_page", lambda *args: writes.append(args))

    # Stop at registration. The fixture may seed only after verification.
    def stop(*args):
        raise RuntimeError("registration")

    monkeypatch.setattr(stateful, "gcli", stop)
    allowed = fault is None or old
    with pytest.raises(RuntimeError, match="registration" if allowed else "guard"):
        stateful.Brain().seed("cid")
    assert bool(writes) == allowed
    assert saved.exists() == (fault != "missing")
    if saved.exists():
        assert saved.read_text() == ("changed" if fault == "mismatch" else "native")


@pytest.mark.parametrize(
    "missing", ["", "cluster", "health", "schema", "home", "proxy"]
)
def test_arm607_waits_for_native_library_before_seeding(missing):
    """A broken Caddy can be observed well before native setup even starts."""
    script = (RUNTIME / "gbrain-history.sh").read_text()
    start = script[script.index("  start() {") : script.index("  sql() {")]
    harness = r"""
set -euo pipefail
arch=arm64
source_image=old
candidate=new
name=history-fixture
brain=brain
data=data
ticks=0
missing="$1"
sleep() { ticks=$((ticks + 1)); }
sql() { [[ $missing != cluster ]] && echo /data/aio/data/postgres; }
schema() { [[ $ticks -ge 2 && $missing != schema ]] && echo 294; }
docker() {
  case "$*" in
    run*) return 0 ;;
    *"od -An"*) echo 62 ;;
    *"http://127.0.0.1:3131/health"*) [[ $ticks -ge 1 && $missing != health ]] ;;
    *"gosu gbrain test -s /data/aio/gbrain-home/.gbrain/config.json"*)
      [[ $ticks -ge 3 && $missing != home ]] ;;
    "logs "*) [[ $missing != proxy ]] && echo "exec format error" ;;
    *) echo "Unplanned Docker command" >&2; exit 85 ;;
  esac
}
"""
    result = subprocess.run(
        [
            "bash",
            "-c",
            harness + start + 'start old v0.60.607.0-aio.1\necho "$ticks"',
            "_",
            missing,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if missing:
        assert result.returncode == 1
        assert "No initialized .607 library" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[-1] == "3"


@pytest.mark.parametrize(
    "mode", ["release", "arm64", "diagnostic", "old", "native", "label", "revision"]
)
@pytest.mark.parametrize("release", ["890", "893"])
def test_registered_history_only_on_exact_native_archive(mode, release):
    script = (RUNTIME / "gbrain-history.sh").read_text()
    harness = r"""
set -euo pipefail
arch=amd64
archive_verified=true
candidate=new
original=old
preflight=patched
mode=$1
if [[ $mode == arm64 ]]; then arch=arm64; fi
if [[ $mode == diagnostic ]]; then archive_verified=false; fi
docker() {
 case "$*" in
  *org.opencontainers.image.version*) if [[ $mode == old || $mode == label ]];then echo trial;else echo v0.60.890.0-aio.1;fi;;
  */VERSION) if [[ $mode == old || $mode == native ]];then echo 0.60.881.0;else echo 0.60.890.0;fi;;
  */HEAD) if [[ $mode == revision ]];then echo wrong;else echo dc67a8c6836fd441179ebedc775574fc519bbb01;fi;;
  *) exit 70;;
 esac
}
trial(){ echo "$*"; }
"""
    if release == "893":
        harness = harness.replace("0.60.890.0", "0.60.893.0").replace(
            "dc67a8c6836fd441179ebedc775574fc519bbb01",
            "7a75cc05bfc7e82435feeac5cd20de68948e4ca4",
        )
    result = subprocess.run(
        ["bash", "-c", harness + script[script.index("failed=0") :], "_", mode],
        env={},
        text=True,
        capture_output=True,
        check=False,
    )
    if mode in ("native", "label", "revision"):
        assert result.returncode != 0 and not result.stdout
        return
    assert result.returncode == 0, result.stderr
    rows = result.stdout.splitlines()
    if mode == "release":
        if release == "893":
            assert rows.pop(0) == (
                "v0.60.890.0-aio.1 "
                "5c2baaf7ede3f0cd1621b5a812ec1f043eb8bb066fd96abf3c4c98224c7291d8"
            )
        assert (
            rows.pop(0)
            == "v0.60.881.0-aio.1 c33c976c71af47b2829a8f591e830288c47ca3720270ac0ff2fbfaaff0fb8b5f"
        )
    assert [r.split()[0] for r in rows] == [
        "sha-17b447a07dae69a60b79d58376404eccccb03086",
        "v0.60.764.0-aio.1",
        "v0.60.607.0-aio.1",
    ]
    assert all(re.fullmatch("[a-f0-9]{64}", r.split()[1]) for r in rows)
