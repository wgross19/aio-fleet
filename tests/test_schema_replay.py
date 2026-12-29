import importlib
import json
import subprocess
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, call

import pytest
import yaml


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.syspath_prepend(str(Path("infra/runtime").resolve()))
    return importlib.import_module("schema_replay")


def test_contiguous_checkpoints(replay):
    assert replay.TARGETS == (350, 351, 354, 355, 358, 362, 364)
    assert list(replay.PENDING) == list(range(344, 365))
    for v in replay.PENDING:
        assert f"'{v}'" in replay.INSTRUMENT
        assert replay.marker(v) == ["--tmpfs", f"/fleet-stamp-{v}:ro"]
        witness = replay.witness(v)
        assert f"l.objid={v} " in witness and f"='{v - 1}'" in witness
        assert "PgSleep" in witness and "a.xact_start IS NOT NULL" in witness


@pytest.mark.parametrize(
    "fault", [None, "source-alias", "not-owned", "config", "operation"]
)
def test_cold_copy_uses_new_volumes_and_read_only_sources(replay, monkeypatch, fault):
    config = "sha256:" + "a" * 64
    keys = replay.MOUNTS[replay.GBRAIN]
    old = dict(zip(keys, ("a" * 64, "b" * 64), strict=True))
    new = dict(zip(keys, ("c" * 64, "d" * 64), strict=True))
    if fault == "source-alias":
        new[keys[1]] = old[keys[0]]
    if fault == "not-owned":
        new[keys[1]] = "installation"
    calls = []
    monkeypatch.setattr(replay, "docker", lambda *a, **kw: calls.append(a))
    if fault:
        with pytest.raises(RuntimeError, match="distinct"):
            replay.cold_copy(
                "tag" if fault == "config" else config,
                old,
                new,
                "other" if fault == "operation" else "copy",
            )
        assert not calls
        return
    replay.cold_copy(config, old, new)
    (args,) = calls
    assert args[:6] == ("run", "--rm", "--network", "none", "--entrypoint", "python3")
    assert (
        "a" * 64 + ":/origin-app:ro" in args and "b" * 64 + ":/origin-brain:ro" in args
    )
    assert sum("volume-nocopy" in item for item in args) == 2
    assert args[-5:] == (config, "-IB", "-c", replay.COLD_COPY, "copy")


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "unknown",
        "mixed",
        "linked",
        "active",
        "nonempty",
        "changed",
        "mode",
        "wrong-major",
        "tablespace",
    ],
)
def test_offline_preparation_only_on_stopped_matching_pg(
    replay, monkeypatch, tmp_path, fault
):
    import os
    import runpy
    import shutil
    import subprocess

    fixture = tmp_path / "cold.py"
    fixture.write_text(replay.COLD_COPY.split("operation = sys.argv")[0])
    sandbox = runpy.run_path(str(fixture))
    src, dst = tmp_path / "original", tmp_path / "branch"
    pg = Path("data/postgres")
    (src / pg / "pg_wal").mkdir(parents=True)
    (src / pg / "pg_tblspc").mkdir()
    (src / pg / "PG_VERSION").write_text("18" if fault == "wrong-major" else "17")
    (src / "state").write_text("private content")
    dst.mkdir()
    if fault == "linked":
        (src / pg / "link").symlink_to(src / "state")
    if fault == "active":
        (src / pg / "postmaster.pid").touch()
    if fault == "nonempty":
        (dst / "existing").touch()
    if fault == "tablespace":
        (src / pg / "pg_tblspc/location").touch()
    assigned = {}
    lstat = Path.lstat

    def observed(path):
        info = lstat(path)
        if path.is_relative_to(src / pg) or path.is_relative_to(dst / pg):
            values = list(info)
            pair = (100, 102)
            if fault == "unknown" or (fault == "mixed" and path.name == "PG_VERSION"):
                pair = (101, 102)
            values[4:6] = assigned.get(path, pair)
            return os.stat_result(values)
        return info

    def assign(path, uid, gid, follow_symlinks):
        assert not follow_symlinks and path.is_relative_to(dst / pg)
        assert (uid, gid) == (997, 997)
        assigned[path] = (uid, gid)

    def copy(args, **kwargs):
        assert args[:3] == ["cp", "-a", "--"] and kwargs["check"]
        shutil.copytree(src, dst, dirs_exist_ok=True)
        if fault == "changed":
            (dst / "state").write_text("different")
        elif fault == "mode":
            (dst / "state").chmod(0o777)

    monkeypatch.setattr(Path, "lstat", observed)
    monkeypatch.setattr(os, "chown", assign)
    monkeypatch.setattr(subprocess, "run", copy)
    if fault:
        with pytest.raises(ValueError, match="cold-copy"):
            sandbox["copy"](src, dst, "prepare")
        assert not assigned
    else:
        sandbox["copy"](src, dst, "prepare")
        assert set(assigned) == {dst / pg, *(dst / pg).iterdir()}
        assert (dst / "state").read_text() == (src / "state").read_text()


@pytest.mark.parametrize("schema", [294, 331, 343, 358, 330])
def test_assisted_upgrade_is_a_separate_stopped_copy(replay, monkeypatch, schema):
    events = Mock()
    for name in ("cold_copy", "refusal", "volumes", "boot", "docker"):
        monkeypatch.setattr(replay, name, getattr(events, name))
    events.docker.side_effect = ["100:102", "997:997"]
    events.volumes.return_value = "blocked"
    events.boot.return_value = nullcontext("cid")
    if schema == 330:
        with pytest.raises(RuntimeError):
            replay.prepare_history("old", "archive", schema, "original", "branch", {})
        assert not events.mock_calls
        return
    replay.prepare_history("old", "archive", schema, "original", "branch", {})
    if schema == 294:
        events.assert_has_calls(
            [
                call.cold_copy("archive", "original", "blocked"),
                call.boot(replay.GBRAIN, "archive", "blocked", {}, pause=True),
                call.refusal("cid", "Check existing database and home ownership"),
                call.cold_copy("archive", "original", "blocked", "compare"),
                call.cold_copy("archive", "original", "branch", "prepare"),
            ]
        )
    else:
        assert events.mock_calls == [call.cold_copy("archive", "original", "branch")]


@pytest.mark.parametrize("owners", [["100:100", "997:997"], ["100:102", "998:998"]])
def test_reject_other_pg_accounts(replay, monkeypatch, owners):
    monkeypatch.setattr(replay, "docker", Mock(side_effect=owners))
    with pytest.raises(RuntimeError, match="account"):
        replay.prepare_history("old", "archive", 294, {}, {}, {})


@pytest.mark.parametrize(
    "fault",
    [None, "host", "context", "runner", "schema", "arch", "alias", "config", "ids"],
)
def test_arm607_only_prepares_a_disposable_copy(replay, monkeypatch, fault):
    old, new = ["sha256:" + c * 64 for c in "ab"]
    ids = [c * 64 for c in "cdef"]
    monkeypatch.setenv(
        "RUNNER_ENVIRONMENT", "local" if fault == "runner" else "github-hosted"
    )
    monkeypatch.setenv("DOCKER_HOST", "foreign" if fault == "host" else "")
    monkeypatch.setenv("DOCKER_CONTEXT", "other" if fault == "context" else "")
    monkeypatch.setenv("POSTGRES_PASSWORD", "synthetic")
    monkeypatch.setenv("GBRAIN_ADMIN_BOOTSTRAP_TOKEN", "synthetic")
    monkeypatch.setattr(
        replay.platform, "machine", lambda: "x86_64" if fault == "arch" else "aarch64"
    )
    calls = Mock()
    for name in ("prepare_history", "archive_interruptions", "cold_copy", "docker"):
        monkeypatch.setattr(replay, name, getattr(calls, name))
    if fault == "alias":
        ids[2] = ids[0]
    if fault == "config":
        new = old
    if fault == "ids":
        ids.pop()
    if fault:
        with pytest.raises(RuntimeError):
            replay.prepare_arm607(old, new, "331" if fault == "schema" else "294", *ids)
        assert not calls.mock_calls
        return
    for action in ("restore", "interrupt", "prepare", "prepare-arm607"):
        with pytest.raises(RuntimeError):
            replay.archive_history(
                action, old, new, "294", *(ids[:2] if action == "interrupt" else ids)
            )
    assert not calls.mock_calls
    replay.prepare_arm607(old, new, "294", *ids)
    assert len(calls.mock_calls) == 1
    args = calls.prepare_history.call_args.args
    assert args[:3] == (old, new, 294)
    assert list(args[3].values()) == ids[:2] and list(args[4].values()) == ids[2:]


@pytest.mark.parametrize(
    "arch,schema,preflight,expected",
    [
        ("arm64", 294, "new", "wait\nquiet\nstop\nprepare-arm607\nfalse"),
        ("arm64", 294, "old", "stop\nfalse"),
        ("arm64", 331, "new", "stop\nfalse"),
        ("arm64", 343, "new", "stop\nfalse"),
        ("amd64", 294, "new", "quiet\nstop\nprepare\ntrue"),
        ("amd64", 343, "new", "quiet\nstop\nprepare\ntrue"),
        ("arm64", 294, "pending", None),
    ],
)
def test_only_arm607_uses_assisted_storage_branch(arch, schema, preflight, expected):
    script = Path("infra/runtime/gbrain-history.sh").read_text()
    branch = script[
        script.index("  arm607=false") : script.index('  start "$candidate"')
    ]
    harness = r"""
set -euo pipefail
arch=$1 initial_schema=$2 preflight=$3 original=old
name=fixture data=data brain=brain
docker() {
  if [[ "$*" == *"timeout 180"* ]]; then
    echo wait
    [[ "$preflight" != pending ]]
  elif [[ "$*" != *"history.md"* ]]; then
    exit 88
  fi
}
sql() { :; }
stop() { echo stop; }
python3() { echo quiet; }
fresh_copy() { echo "$1"; }
"""
    result = subprocess.run(
        [
            "bash",
            "-c",
            harness + branch + 'echo "$staged"',
            "_",
            arch,
            str(schema),
            preflight,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if expected is None:
        assert result.returncode == 1 and "first work did not settle" in result.stderr
        assert result.stdout.strip() == "wait"
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected


@pytest.mark.parametrize(
    "target, fault",
    [
        (343, None),
        (354, None),
        (355, None),
        (355, "advanced"),
        (355, "marker"),
        (358, None),
        (358, "advanced"),
        (358, "marker"),
        (362, None),
        (362, "marker"),
        (362, "advanced"),
        (364, None),
        (364, "advanced"),
        (364, "marker"),
        (363, "unknown"),
        (356, "unknown"),
    ],
)
def test_interrupted_archive_never_reuses_a_failed_copy(
    replay, monkeypatch, target, fault
):
    copies = []
    attempts = []
    stops = []
    holds = []

    def clone(config, src, branch):
        assert src == "cold" and config == "archive" and branch not in copies
        copies.append(branch)

    def boot(app, config, branch, env, extra=(), pause=False):
        assert branch == copies[-1] and app == replay.GBRAIN
        attempts.append((config, branch, extra, pause))
        return nullcontext("new" if pause else "old")

    def query(cid, sql, db):
        assert db == "gbrain"
        if sql == replay.VERSION:
            if cid == "old":
                return "343"
            return str(stops[-1] - (0 if fault == "advanced" else 1))
        assert sql == replay.INSTRUMENT and cid == "old"

    def refuse(cid, text):
        assert cid == "new" and "Restore a verified recovery copy" in text
        holds.append(cid)

    def docker(*args):
        assert (
            args[0] == "exec"
            and args[1] == "new"
            and args[-1].endswith("aio-migration.json")
        )
        return json.dumps({"from": 343, "to": 354 if fault == "marker" else target})

    monkeypatch.setattr(replay, "volumes", lambda *_: len(copies) + 1)
    monkeypatch.setattr(replay, "cold_copy", clone)
    monkeypatch.setattr(replay, "stop_at", lambda cid, revision: stops.append(revision))
    monkeypatch.setattr(replay, "boot", boot)
    monkeypatch.setattr(replay, "query", query)
    monkeypatch.setattr(replay, "refusal", refuse)
    monkeypatch.setattr(replay, "docker", docker)
    if fault:
        with pytest.raises(RuntimeError):
            replay.archive_interruptions("old", "archive", target, "cold", {})
        assert len(copies) == (0 if fault == "unknown" else 1)
        return
    replay.archive_interruptions("old", "archive", target, "cold", {})
    assert stops == list(range(344, target + 1))
    assert len(copies) == len(holds) == len(stops)
    for i, revision in enumerate(stops):
        assert attempts[i * 3 : i * 3 + 3] == [
            ("old", i + 1, (), False),
            ("archive", i + 1, replay.marker(revision), True),
            ("archive", i + 1, (), True),
        ]


@pytest.mark.parametrize("revision", [343, 365, "344", 344.0, None])
def test_invalid_target(replay, revision):
    with pytest.raises(RuntimeError, match="checkpoint"):
        replay.witness(revision)


@pytest.mark.parametrize("hit", ["0", "1", "2"])
def test_kill_only_on_specific_witness(replay, monkeypatch, hit):
    calls = []

    def docker(op, *args):
        calls.append(op)
        if op == "inspect":
            return "137" if "kill" in calls else "true"

    monkeypatch.setattr(replay, "docker", docker)
    monkeypatch.setattr(replay, "diagnostics", lambda _: None)
    monkeypatch.setattr(replay.time, "sleep", lambda _: None)
    monkeypatch.setattr(replay, "query", lambda *args: hit)
    if hit == "1":
        replay.stop_at("abc", 344)
        assert calls == ["inspect", "kill", "inspect"]
    else:
        with pytest.raises(RuntimeError, match="Did not observe"):
            replay.stop_at("abc", 344)
        assert "kill" not in calls


@pytest.mark.parametrize("bad", [None, 0, 1, 2, 3, 4, 5])
@pytest.mark.parametrize("version", [343, 350, 351, 354, 355, 358, 362, 364])
def test_missing_index_table_or_leftover_trigger(replay, monkeypatch, bad, version):
    rows = [
        str(version),
        *(["0" if version == 343 else "6"] * 2),
        "0",
        "t" if version >= 351 else "f",
        *(["3", "t"] if version >= 354 else ["t"]),
        *(["t"] if version >= 355 else []),
        *(["t"] * 3 if version >= 358 else []),
        *(["t"] * 4 if version >= 362 else []),
        *(["t"] if version == 364 else []),
    ]
    if bad is not None:
        rows[bad] = {"t": "f", "f": "t", "3": "2"}.get(rows[bad], "1")
    monkeypatch.setattr(replay, "query", lambda *args: rows.pop(0))
    preview = Mock()
    monkeypatch.setattr(replay, "projection_preview", preview)
    if bad is not None:
        with pytest.raises(RuntimeError):
            replay.verify("abc", version)
    else:
        replay.verify("abc", version)
        assert not rows
        assert preview.call_count == int(version >= 354)


@pytest.mark.parametrize("result", ["t", "f", "", "t\nf", "unknown"])
def test_episode_migration_keeps_sources_private_and_unenrolled(
    replay, monkeypatch, result
):
    values = iter(["355", "6", "6", "0", "t", "3", "t", result])
    checks = []

    def query(cid, sql, db):
        assert cid == "fixture" and db == "gbrain"
        checks.append(sql)
        return next(values)

    monkeypatch.setattr(replay, "query", query)
    monkeypatch.setattr(replay, "projection_preview", lambda _: None)
    if result == "t":
        replay.verify("fixture", 355, named=True)
    else:
        with pytest.raises(RuntimeError, match="episode schema"):
            replay.verify("fixture", 355, named=True)
    assert checks[-2:] == [replay.NAMED_PROJECTION, replay.EPISODES]
    assert "source_id='my-brain' AND slug='trial-before'" in replay.NAMED_PROJECTION
    assert "notes/flight-log" not in replay.NAMED_PROJECTION
    for marker in (
        "episode_enrollments",
        "episode_source_cleanup_claims",
        "episode_replay_seals",
        "episode_evidence",
    ):
        assert f"NOT EXISTS (SELECT FROM public.{marker})" in replay.EPISODES
    for marker in (
        "relrowsecurity",
        "acl.grantee=0",
        "confdeltype",
        "indisvalid",
        "episode_source_cleanup_claims_expires_idx",
        "episode_evidence_skill",
    ):
        assert marker in replay.EPISODES


@pytest.mark.parametrize("result", ["f", "", "t\nf", "pending"])
def test_small_projection_must_match_populated_chunks(replay, monkeypatch, result):
    rows = iter(["354", "6", "6", "0", "t", "3", result])
    checks = []

    def query(cid, sql, db):
        assert cid == "fixture" and db == "gbrain"
        checks.append(sql)
        return next(rows)

    monkeypatch.setattr(replay, "query", query)
    with pytest.raises(RuntimeError, match="Incomplete chunk projection"):
        replay.verify("fixture", 354)
    assert checks[-2:] == [replay.SEARCH_INDEXES, replay.PROJECTION]
    for name in (
        "idx_facts_fts",
        "idx_facts_fts_next",
        "idx_facts_fts_old",
        "pages_source_lower_path_idx",
        "idx_chunk_fts_l8b",
    ):
        assert name in replay.SEARCH_INDEXES
    for marker in (
        "search.chunk_fts_state",
        "idx_chunks_search_vector",
        "FULL JOIN public.chunk_fts",
        "notes/flight-log",
        "actual.search_vector",
        "actual.source_id",
        "actual.slug",
        "actual.body_generation",
        "gbrain_chunk_fts_pages_routing_trg",
        "gbrain_chunk_fts_chunks_ins_trg",
        "gbrain_chunk_fts_chunks_upd_trg",
    ):
        assert marker in replay.PROJECTION


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "state",
        "indexValid",
        "rlsReadable",
        "selectable",
        "sampledDrift",
        "drift",
        "needs_apply",
    ],
)
def test_native_preview_is_read_only_and_matches_projection(replay, monkeypatch, fault):
    status = {
        "state": "ready",
        "indexValid": True,
        "rlsActive": True,
        "rlsReadable": True,
        "selectable": True,
        "sampledDrift": {"total": 0},
    }
    if fault in status:
        status[fault] = None
    elif fault == "drift":
        status["sampledDrift"]["total"] = 1
    preview = {
        "kind": "chunk-fts",
        "mode": "preview",
        "needs_apply": fault == "needs_apply",
        "status": status,
    }
    cli = Mock(return_value=json.dumps(preview))
    monkeypatch.setattr(replay, "gcli", cli)
    if fault:
        with pytest.raises(RuntimeError, match="Native keyword"):
            replay.projection_preview("fixture")
    else:
        replay.projection_preview("fixture")
    cli.assert_called_once_with("fixture", "repair", "chunk-fts", "--dry-run", "--json")


@pytest.mark.parametrize("env", ["RUNNER_ENVIRONMENT", "DOCKER_HOST", "DOCKER_CONTEXT"])
def test_reject_external_runner(replay, monkeypatch, env):
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setenv(env, "other")
    with pytest.raises(RuntimeError, match="Disposable"):
        replay.main()


def test_trial_permissions():
    wf = yaml.safe_load(Path(".github/workflows/schema-replay.yml").read_text())
    assert wf["permissions"] == {"contents": "read"}
    job = wf["jobs"]["schema"]
    assert job["strategy"]["matrix"]["runner"] == ["ubuntu-24.04", "ubuntu-24.04-arm"]
    assert job["env"] == {
        "WRAPPER": "37319e9f87f172fed1b14826dd6de0de178db9e8",
        "PREVIOUS": "fbad92a1cdef8ee36ef45c6d168bfc9d08d18ab5",
        "UPGRADE": "${{ matrix.fixture.commit }}",
        "VERSION": "${{ matrix.fixture.version }}",
        "TARGET_SCHEMA": "${{ matrix.fixture.schema }}",
    }
    assert job["strategy"]["matrix"]["fixture"] == [
        {
            "version": "v0.60.849.0",
            "schema": 350,
            "commit": "d9b304079c281f1f9f91671d1c4e8782a638a359",
        },
        {
            "version": "v0.60.851.0",
            "schema": 351,
            "commit": "3a346bd51384cd1fdd6905d82d6de5f033e287c4",
        },
        {
            "version": "v0.60.857.0",
            "schema": 354,
            "commit": "220e6559db7e0b70a7b522a99a2e074feaa4ac35",
        },
        {
            "version": "v0.60.862.0",
            "schema": 355,
            "commit": "0ea2ef9700f1f7451ae6262267ceeb5c8fba7656",
        },
        {
            "version": "v0.60.873.0",
            "schema": 358,
            "commit": "90bae465609f05fedd7cfbed23b8727c5342cd04",
        },
    ]
    assert job["strategy"]["matrix"]["include"] == [
        {
            "runner": "ubuntu-24.04",
            "fixture": {
                "schema": 362,
                "version": "v0.60.890.0",
                "commit": "dc67a8c6836fd441179ebedc775574fc519bbb01",
            },
        }
    ]
    assert "matrix.fixture.version" in job["name"]
    assert all(
        s["with"]["persist-credentials"] is False
        for s in job["steps"]
        if s.get("uses", "").startswith("actions/checkout@")
    )


@pytest.mark.parametrize("result", ["", "9", "8\n8", "0", "8"])
def test_clock_is_read_only_after_recreation(replay, monkeypatch, result):
    calls = []

    def query(cid, sql, db):
        calls.append(sql)
        return result

    monkeypatch.setattr(replay, "query", query)
    if result == "8":
        assert replay.publication_clock("new") == "8"
        assert calls == [replay.CLOCK, replay.READ_CLOCK]
        calls.clear()
        assert replay.publication_clock("recreated", "8") == "8"
    else:
        with pytest.raises(RuntimeError):
            replay.publication_clock("recreated", "8")
    assert calls == [replay.READ_CLOCK]


@pytest.mark.parametrize(
    "target", [349, 352, 353, 356, 357, 359, 360, 361, 363, 365, 354.0, "350", None]
)
def test_unknown_target_refused_before_boot(replay, target):
    with pytest.raises(RuntimeError, match="Invalid schema"):
        replay.trial("amd64", None, target)


@pytest.mark.parametrize("target", [350, 351, 354, 355, 358, 362, 364])
def test_replay_keeps_rollback_and_original_off_new_image(replay, monkeypatch, target):
    events = Mock()
    for name in (
        "seed_brain",
        "wait_for_snapshot_source",
        "wait_for_snapshot_storage",
        "snapshot",
        "copy_restore",
        "verify",
        "vector_identity",
        "query",
        "stop_at",
        "publication_clock",
    ):
        monkeypatch.setattr(replay, name, getattr(events, name))
    paths = iter(("original", "upgrade", "rollback", "staging"))

    def volumes(stack, keys):
        prefix = next(paths)
        return {path: prefix + path for path in keys}

    def boot(app, config, storage, env, extra=(), pause=False):
        side = storage["/data/aio"].split("/")[0]
        assert config == (
            "upgrade:local"
            if side == "upgrade" and (pause or events.stop_at.called)
            else "previous:local"
        )
        if pause:
            assert extra == replay.marker(344 + events.stop_at.call_count)
        return nullcontext(side)

    events.snapshot.return_value = "backup"
    events.seed_brain.return_value = "identity"
    events.publication_clock.return_value = "18"
    events.Brain.return_value.env = {}
    monkeypatch.setattr(replay, "Brain", events.Brain)
    monkeypatch.setattr(replay, "volumes", volumes)
    monkeypatch.setattr(replay, "image", lambda ref, arch: ref)
    monkeypatch.setattr(replay, "boot", boot)
    replay.trial("amd64", None, target)
    events.assert_has_calls(
        [
            call.wait_for_snapshot_source("original", "identity"),
            call.Brain().seed("original"),
            call.verify("original", 343),
            call.vector_identity("original", seed=True),
            call.wait_for_snapshot_storage("original"),
            call.snapshot("original"),
        ]
    )
    assert events.stop_at.call_args_list == [
        call("upgrade", v) for v in range(344, target + 1)
    ]
    assert [v.args[-1]["/data/aio"] for v in events.copy_restore.call_args_list] == [
        "upgrade/data/aio",
        "rollback/data/aio",
    ]
    assert events.query.call_args_list == [
        call("upgrade", sql, "gbrain") for sql in (replay.INSTRUMENT, replay.CLEANUP)
    ]
    assert events.publication_clock.call_args_list == (
        [call("upgrade"), call("upgrade", "18")] if target >= 351 else []
    )
    assert events.Brain.return_value.edit.call_args_list == [
        call("upgrade"),
        call("rollback"),
    ]
    assert events.vector_identity.call_args_list == [
        call("original", seed=True),
        call("upgrade"),
        call("upgrade"),
        call("upgrade"),
        call("rollback"),
        call("rollback"),
        call("original"),
    ]
    assert events.verify.call_args_list == [
        call("original", 343),
        call("upgrade", 343),
        call("upgrade", target),
        call("upgrade", target),
        call("rollback", 343),
        call("rollback", 343),
        call("original", 343),
    ]


@pytest.mark.parametrize(
    "index, reason",
    [(0, "receipt acknowledgments"), (1, "continuity ledger"), (2, "derived coverage")],
)
@pytest.mark.parametrize("bad", ["f", "", "t\nf", "1"])
def test_durable_schema_failures_stop_replay(replay, monkeypatch, index, reason, bad):
    checks = [replay.ACKNOWLEDGMENTS, replay.CONTINUITY, replay.DERIVED_COVERAGE]
    results = iter(["358", "6", "6", "0", "t", "3", "t", "t", *(["t"] * index), bad])
    calls = []

    def query(cid, sql, db):
        assert (cid, db) == ("fixture", "gbrain")
        calls.append(sql)
        return next(results)

    monkeypatch.setattr(replay, "query", query)
    monkeypatch.setattr(replay, "projection_preview", lambda _: None)
    with pytest.raises(RuntimeError, match=reason):
        replay.verify("fixture", 358, named=True)
    assert calls[7:] == [replay.EPISODES, *checks[: index + 1]]
    assert "acknowledged_revision IS NOT NULL" in checks[0]
    assert "indisunique" in checks[1] and "acl.grantee=0" in checks[1]
    for marker in (
        "convalidated",
        "indisvalid AND indisready AND indislive",
        "page_extraction_state_due_idx",
        "page_extraction_state_authority_req_idx",
        "derived.facts_durable_since_at",
    ):
        assert marker in checks[2]


@pytest.mark.parametrize(
    "name,reason",
    [
        ("VECTOR_INDEX", "vector indexes"),
        ("LIBRARIES", "libraries"),
        ("CLOSING_MARKS", "closing marks"),
        ("KEPT_PAGES", "kept pages"),
    ],
)
def test_890_object_checks_are_mandatory(replay, monkeypatch, name, reason):
    rows = iter(["362", "6", "6", "0", "t", "3"])

    def query(cid, sql, db):
        if sql == getattr(replay, name):
            return "f"
        return next(rows, "t")

    monkeypatch.setattr(replay, "query", query)
    monkeypatch.setattr(replay, "projection_preview", lambda _: None)
    with pytest.raises(RuntimeError, match=reason):
        replay.verify("fixture", 362, named=True)


@pytest.mark.parametrize("bad", [None, "schema", "marker", "stamp"])
@pytest.mark.parametrize("start,target", [(358, 362), (358, 364), (362, 364)])
def test_fresh_copy_for_each_interruption(replay, monkeypatch, bad, start, target):
    action = f"interrupt-{start}"
    old, new = ["sha256:" + x * 64 for x in "ab"]
    data = ["c" * 64, "d" * 64]
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    for k in ("DOCKER_CONTEXT", "DOCKER_HOST"):
        monkeypatch.delenv(k, raising=False)
    for k in ("POSTGRES_PASSWORD", "GBRAIN_ADMIN_BOOTSTRAP_TOKEN"):
        monkeypatch.setenv(k, "synthetic")
    monkeypatch.setattr(replay.platform, "machine", lambda: "x86_64")
    copies, checks, stops = [], [], []

    def fresh(stack, keys):
        return dict(
            zip(keys, (f"{len(copies) * 2 + i:064x}" for i in (1, 2)), strict=True)
        )

    def copy(config, src, dst):
        assert list(src.values()) == data and config == new and dst not in copies
        copies.append(dst)

    def docker(*args, stdin=None):
        if args[0] == "run":
            assert "--network" in args and "none" in args and old in args
            assert copies[-1]["/data/aio"] + ":/data/aio" in args
            assert all(name not in " ".join(args) for name in data)
            assert replay.INSTRUMENT in stdin
            checks.append(copies[-1])
            return "357" if bad == "schema" else str(start)
        assert args[0] == "exec" and args[-1].endswith("aio-migration.json")
        return json.dumps({"from": 343 if bad == "marker" else start, "to": target})

    def boot(app, config, paths, env, extra=(), pause=False):
        assert config == new and paths == checks[-1] and pause
        return nullcontext("trial")

    monkeypatch.setattr(replay, "volumes", fresh)
    monkeypatch.setattr(replay, "cold_copy", copy)
    monkeypatch.setattr(replay, "boot", boot)
    monkeypatch.setattr(replay, "docker", docker)
    monkeypatch.setattr(replay, "stop_at", lambda cid, v: stops.append(v))
    monkeypatch.setattr(replay, "refusal", Mock())
    monkeypatch.setattr(replay, "query", lambda *_: str(stops[-1] - (bad != "stamp")))
    for wrong in ("358", "361", "363"):
        with pytest.raises(RuntimeError, match="Unreviewed"):
            replay.archive_history(action, old, new, wrong, *data)
    assert not copies
    if bad:
        with pytest.raises(RuntimeError):
            replay.archive_history(action, old, new, str(target), *data)
        assert len(copies) == 1
        return
    replay.archive_history(action, old, new, str(target), *data)
    assert checks == copies and len(copies) == target - start
    assert stops == list(range(start + 1, target + 1))
    assert replay.refusal.call_count == target - start


@pytest.mark.parametrize("result", ["f", "", "t\nf", "unknown"])
def test_364_requires_ready_lookup_indexes(replay, monkeypatch, result):
    rows = iter(["364", "6", "6", "0", "t", "3"])

    def query(cid, sql, db):
        if sql == replay.LOOKUP_INDEXES:
            for check in (
                "indisvalid",
                "indisready",
                "indislive",
                "idx_pages_person_keys",
                "idx_fact_withdrawals_hash",
                "idx_content_chunks_claim_key",
                "idx_pages_facts_fence",
            ):
                assert check in sql
            return result
        return next(rows, "t")

    monkeypatch.setattr(replay, "query", query)
    monkeypatch.setattr(replay, "projection_preview", lambda _: None)
    with pytest.raises(RuntimeError, match="lookup indexes"):
        replay.verify("fixture", 364, named=True)
