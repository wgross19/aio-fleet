import importlib
import json
from contextlib import nullcontext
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
        replay.interrupt("owned", "920fda077c7e")
        assert ("kill", "--signal=KILL", "owned") in calls
    else:
        with pytest.raises(RuntimeError, match="witness"):
            replay.interrupt("owned", "920fda077c7e")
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


def test_all_honcho_boundaries(replay):
    assert list(replay.BOUNDARIES) == [
        "b7c1d9e4a2f6",
        "b8c2e4f1a9d3",
        "920fda077c7e",
        "c4d9e1a7b2f6",
        "34f66b471abf",
        "f56e3a1e49e8",
    ]
    for revision, (tag, table, clause) in replay.BOUNDARIES.items():
        ddl, witness = replay.statements(revision)
        assert tag in ddl and table in ddl and table in witness
        assert clause in ddl and clause in witness
        assert "pg_advisory_xact_lock" in ddl and "PgSleep" in witness
    with pytest.raises(KeyError):
        replay.statements("not-a-revision")


@pytest.mark.parametrize(
    "error,rows,ok",
    [
        (None, "0", False),
        ("other", "0", False),
        ("'recovery_required'", "1", False),
        ("'recovery_required'", "0", True),
    ],
)
def test_reservation_control(replay, monkeypatch, error, rows, ok):
    calls = []

    def cli(*args, **kwargs):
        if error:
            raise RuntimeError(error)

    def docker(*args, **kwargs):
        calls.append(args)
        return rows

    monkeypatch.setattr(replay, "gcli", cli)
    monkeypatch.setattr(replay, "docker", docker)
    if not ok:
        with pytest.raises(RuntimeError):
            replay.blocked_write("fixture", "notes/rejected")
    else:
        replay.blocked_write("fixture", "notes/rejected")
        assert calls[0][-3:] == ("!", "-e", "/source/brain/notes/rejected.md")
        assert "psql" in calls[1]


@pytest.mark.parametrize("archive", [None, "sha256:" + "9" * 64])
def test_saved_client_original_paths(replay, monkeypatch, archive, capsys):
    import gbrain_config as native

    sequence, grants, checks, marker = [], [], [], []
    layouts = list(replay.layouts())

    def boot(app, image, paths, env):
        assert image == (archive or "previous:local")
        if "EMBEDDING_MODEL" in env:
            assert env["EMBEDDING_MODEL"] == "none"
            assert "/my-brain" not in paths
            sequence.append([])
            marker.clear()
        sequence[-1].append(dict(paths))
        return nullcontext("fixture")

    def sql(cid, command, db):
        assert db == "gbrain"
        if command == "SHOW data_directory":
            return (
                "/data/aio/data/postgres"
                if "/data/aio" in sequence[-1][-1]
                else "/data/postgres"
            )
        if command.lstrip().startswith("SELECT client_id"):
            home = replay.saved_home(sequence[-1][-1])
            assert command == replay.SAVED_SCOPE.format(home=home)
            assert f"s.local_path='{home}/secondary'" in command
            return grants[-1][0]
        if command.startswith("SELECT sum"):
            return str(sum(marker))
        marker.append(301 if command.startswith("CREATE") else 302)

    def register(cid):
        keys = ["fixture-" + str(len(grants)), "synthetic-secret-" + str(len(grants))]
        grants.append(keys)
        return keys

    def connect(cid, keys, *, cert):
        paths = sequence[-1][-1]
        assert keys is grants[len(sequence) - 1]
        assert cert == replay.certificate(paths)
        return keys

    def check(cid, call, home):
        assert home == replay.saved_home(sequence[-1][-1])
        checks.append(call)

    phases = []
    monkeypatch.setattr(replay, "boot", boot)
    monkeypatch.setattr(replay, "query", sql)
    monkeypatch.setattr(replay, "image", lambda ref, arch: ref)
    monkeypatch.setattr(replay, "volumes", lambda stack, paths: {p: p for p in paths})
    monkeypatch.setattr(replay, "wait_for_saved_source", lambda *args: None)
    monkeypatch.setattr(replay, "missing_reservation", lambda config: None)
    monkeypatch.setattr(replay, "docker", lambda *args: "fingerprint")
    monkeypatch.setattr(replay, "alias_hold", lambda *args: phases.append("held"))
    monkeypatch.setattr(native, "seed_pages", lambda *args: None)
    monkeypatch.setattr(native, "client", register)
    monkeypatch.setattr(native, "connect", connect)
    monkeypatch.setattr(
        native, "edit_known_page", lambda cid, call, phase, source: phases.append(phase)
    )
    monkeypatch.setattr(native, "check_secondary", check)
    replay.gbrain("amd64", archive)
    assert len(grants) == len(sequence) == len(layouts) == 6
    assert len(checks) == len(phases) == 21
    for steps, grant, (_, _, _, source) in zip(sequence, grants, layouts, strict=True):
        assert checks.count(grant) == len(steps)
        assert steps[0] == steps[-1]
        assert steps[1] == steps[2]
        assert steps[0]["/source/brain"] == steps[1][source]
        expected = (
            ["before", "held", "held", "after"]
            if source == "/my-brain"
            else ["before", "after", "again"]
        )
        assert phases[: len(steps)] == expected
        del phases[: len(steps)]
    out, err = capsys.readouterr()
    assert out.count("Recovery only") == 3 and out.count("Same-image replacements") == 3
    assert "synthetic-secret" not in out + err


@pytest.mark.parametrize(
    "fault", [None, "status", "exposed", "read", "scope", "write", "changed", "disk"]
)
def test_saved_alias_recovery(replay, monkeypatch, fault):
    count = 0

    def docker(op, cid, cmd, *args):
        nonlocal count
        if cmd == "cat" and args[0].endswith("aio-status.json"):
            return json.dumps(
                {
                    "state": "ready" if fault == "status" else "recovery_required",
                    "source": "default",
                }
            )
        if cmd == "sh":
            if fault == "exposed":
                raise RuntimeError("writer ready")
            return
        assert args == ("/my-brain/trial-before.md",)
        if cmd == "cat":
            return "first620"
        assert cmd == "sha256sum"
        count += 1
        return "different" if count > 1 and fault == "disk" else "same"

    def call(n, op, **params):
        assert params["slug"] == "trial-before" and params["source_id"] == "default"
        if op == "get_page":
            value = {
                "content": "first620",
                "revision": "two" if n == 4 and fault == "changed" else "one",
            }
            error = fault == "read"
        else:
            assert op == "put_page" and n == 3 and params["expected_revision"] == "one"
            value = {
                "write_error": (
                    "scope_denied" if fault == "scope" else "recovery_required"
                )
            }
            error = fault != "write"
        return {"isError": error, "content": [{"text": json.dumps(value)}]}

    monkeypatch.setattr(replay, "docker", docker)
    with pytest.raises(RuntimeError) if fault else nullcontext():
        replay.alias_hold("fixture", call, "/var/lib/gbrain")
    if not fault:
        assert count == 2


@pytest.mark.parametrize("found", ["", "different", "original\nduplicate"])
def test_saved_grant_must_be_the_original(replay, monkeypatch, found):
    monkeypatch.setattr(replay, "query", lambda *args: found)
    with pytest.raises(RuntimeError, match="source/grant"):
        replay.saved_client(
            "fixture", ["original", "synthetic"], {}, "before", "fingerprint"
        )


@pytest.mark.parametrize("home", ["/data/aio/gbrain-home", "/var/lib/gbrain"])
def test_saved_private_document_changed(replay, monkeypatch, home):
    import gbrain_config as native

    paths = {"/data/aio": "fixture"} if home.startswith("/data") else {}
    monkeypatch.setattr(replay, "query", lambda *args: "original")
    monkeypatch.setattr(native, "connect", lambda *args, **kw: None)
    monkeypatch.setattr(native, "edit_known_page", lambda *args: None)
    monkeypatch.setattr(native, "check_secondary", lambda *args: None)

    def changed(*args):
        assert args[-1] == home + "/secondary/sealed-note.md"
        return "different"

    monkeypatch.setattr(replay, "docker", changed)
    with pytest.raises(RuntimeError, match="Private document changed"):
        replay.saved_client("fixture", ["original"], paths, "again", "first")


@pytest.mark.parametrize("which", [8, 9])
@pytest.mark.parametrize(
    "reason",
    [
        "permission_denied",
        "recovery_required",
        "unauthorized",
        "internal_error",
        "leak",
    ],
)
def test_saved_scope_specific_denial(replay, monkeypatch, which, reason):
    import gbrain_config as native

    def call(index, name, **kw):
        assert kw["source_id"] == "secondary"
        error = {"error": "permission_denied"}
        if which == index:
            if reason == "leak":
                error["message"] = "amberwing463"
            else:
                error["error"] = reason
        return {"isError": True, "content": [{"text": json.dumps(error)}]}

    monkeypatch.setattr(native, "docker", lambda *args: "0")
    with (
        nullcontext() if reason == "permission_denied" else pytest.raises(RuntimeError)
    ):
        native.check_secondary("fixture", call)
