import importlib
from pathlib import Path

import pytest
import yaml


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.syspath_prepend(str(Path("infra/runtime").resolve()))
    return importlib.import_module("schema_replay")


def test_contiguous_checkpoints(replay):
    assert list(replay.PENDING) == list(range(344, 351))
    for v in replay.PENDING:
        assert f"'{v}'" in replay.INSTRUMENT
        assert replay.marker(v) == ["--tmpfs", f"/fleet-stamp-{v}:ro"]
        witness = replay.witness(v)
        assert f"l.objid={v} " in witness and f"='{v - 1}'" in witness
        assert "PgSleep" in witness and "a.xact_start IS NOT NULL" in witness


@pytest.mark.parametrize("revision", [343, 351, "344", 344.0, None])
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


@pytest.mark.parametrize("bad", [None, 0, 1, 2, 3])
@pytest.mark.parametrize("version", [343, 350])
def test_missing_index_table_or_leftover_trigger(replay, monkeypatch, bad, version):
    rows = [str(version), *(["6" if version == 350 else "0"] * 2), "0"]
    if bad is not None:
        rows[bad] = "1"
    monkeypatch.setattr(replay, "query", lambda *args: rows.pop(0))
    if bad is not None:
        with pytest.raises(RuntimeError):
            replay.verify("abc", version)
    else:
        replay.verify("abc", version)
        assert not rows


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
        "UPGRADE": "d9b304079c281f1f9f91671d1c4e8782a638a359",
    }
    assert all(
        s["with"]["persist-credentials"] is False
        for s in job["steps"]
        if s.get("uses", "").startswith("actions/checkout@")
    )
