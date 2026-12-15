import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from aio_fleet import journal as j

REPO = j.load_manifest(Path(__file__).parents[1] / "fleet.yml").repo("fastcrw-aio")
NOW = datetime.fromisoformat("2026-12-15T05:37:00Z")


def configure(monkeypatch, moved=False):
    seen = []

    def fake(repo, now, previous):
        seen.append(previous)
        return {
            "app": repo.name,
            "previous": ["v1.0.0-aio.1"],
            "upstream": "us/crw",
            "candidate": {
                "slot": f"{repo.name}/stable/{now.astimezone(j.EASTERN).date()}",
                "tag": "v1.0.2",
                "history": [],
                "included_tags": ["v1.0.1", "v1.0.2"],
                "upstream_sha": ("a" if not moved or len(seen) == 1 else "b") * 40,
            },
        }

    monkeypatch.setattr(j, "discover", fake)
    monkeypatch.setattr(j, "resolve_github_tarball_sha", lambda *_: "1" * 64)
    return seen


def test_catchup_freeze_and_retry(monkeypatch):
    seen = configure(monkeypatch)
    assert j.advance(REPO, None, NOW - timedelta(seconds=1)) is None
    first = j.advance(REPO, None, NOW)
    assert j.advance(REPO, first, NOW + timedelta(hours=14)) == first
    assert len(seen) == 2
    next_entry = j.advance(REPO, first, NOW + timedelta(days=3))
    assert next_entry["plan"]["window_start"] == "2026-12-15"
    assert next_entry["plan"]["window_end"] == "2026-12-18"
    assert next_entry["plan"]["candidate"]["tarball_sha256"] == "1" * 64
    first["plan"]["previous"] = []
    with pytest.raises(ValueError, match="validation"):
        j.advance(REPO, first, NOW)


def test_moved_tag_does_not_close_window(monkeypatch):
    configure(monkeypatch, True)
    state = j.initial()
    assert j.collect(SimpleNamespace(repos={REPO.name: REPO}), state, NOW) == {
        REPO.name: "ValueError"
    }
    assert state == j.initial()


def test_shared_branch_lost_update(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.chdir(checkout)
    j.git("init")
    j.git("remote", "add", "origin", str(remote))
    assert j.read() == (None, j.initial())
    old = j.write(None, j.initial())
    assert j.read() == (old, j.initial())
    state = j.initial()
    state["apps"]["one"] = {"closed": "2026-12-14"}
    fresh = j.write(old, state)
    with pytest.raises(RuntimeError, match="push"):
        j.write(old, j.initial())
    assert j.read() == (fresh, state)
    with pytest.raises(RuntimeError, match="push"):
        j.write(None, {"apps": {}, "mode": "shadow", "schema": 2})


def test_untrusted_event_cannot_record(monkeypatch):
    monkeypatch.setattr("sys.argv", ["journal", "--record"])
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    with pytest.raises(SystemExit, match="default branch"):
        j.main()


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_checkpoint_entry_points(monkeypatch, event):
    monkeypatch.setattr("sys.argv", ["journal", "--record"])
    env = {
        "GITHUB_REPOSITORY": "wgross19/aio-fleet",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_EVENT_NAME": event,
        "GITHUB_WORKFLOW_REF": "wgross19/aio-fleet/.github/workflows/stable-checkpoint.yml@refs/heads/main",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    for key, value in env.items():
        monkeypatch.setenv(key, "untrusted")
        with pytest.raises(SystemExit, match="default branch"):
            j.main()
        monkeypatch.setenv(key, value)
    writes = []
    monkeypatch.setattr(j, "read", lambda: (None, j.initial()))
    monkeypatch.setattr(j, "collect", lambda _, state, now: state.update(test=True))
    monkeypatch.setattr(j, "write", lambda parent, state: writes.append(state))
    assert j.main() == 0
    assert writes == [{**j.initial(), "test": True}]
