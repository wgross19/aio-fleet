import subprocess

import pytest

from aio_fleet.journal import git, transaction
from aio_fleet.release_ledger import Hold, Ledger
from test_promotion import example


def setup(tmp_path, monkeypatch, args):
    repo, state = args["repo"], args["state"]
    remote = tmp_path / "origin"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True)
    checkout = tmp_path / "worker"
    checkout.mkdir()
    monkeypatch.chdir(checkout)
    git("init")
    git("remote", "add", "origin", str(remote))
    previous = "v1.2.0-aio.1"
    ledger = Ledger(repo)
    ledger.seed(previous, "2026-12-13")
    plan = dict(
        app=repo.name,
        previous=[previous],
        window_start="2026-12-14",
        window_end="2026-12-15",
        candidate=dict(
            slot=repo.name + "/stable/2026-12-15",
            tag="v1.2.3",
            upstream_sha=state["upstream_sha"],
        ),
    )
    return ledger, dict(plan=plan, closed="2026-12-14", id=transaction(plan))


def test_crash_restart_and_deferred_catalog(tmp_path, monkeypatch):
    args = example()
    args.pop("checkpoint")
    repo = args.pop("repo")
    ledger, entry = setup(tmp_path, monkeypatch, dict(args, repo=repo))
    state = args["state"]
    store = args["registry"]
    stale = Ledger(repo)
    key = ledger.reserve(entry, state["version"])
    assert Ledger(repo).reserve(entry, state["version"]) == key
    with pytest.raises(Hold):
        stale.reserve(entry, state["version"])
    with pytest.raises(Hold):
        ledger.reserve(entry, "v1.2.3-aio.2")
    copy = store.copy

    def crash(src, dst):
        copy(src, dst)
        if dst == "first:latest":
            raise TimeoutError

    store.copy = crash
    with pytest.raises(TimeoutError):
        ledger.distribute(key, **args)
    store.copy = copy
    resumed = Ledger(repo)
    assert len(resumed.data["active"]["verified"]) == 2
    with pytest.raises(Hold):
        resumed.distribute(key, **dict(args, digest="sha256:" + "a" * 64))
    resumed.distribute(key, **args)
    assert len(store.moves) == 4
    with pytest.raises(Hold):
        resumed.close(key, dict(state, ca_feed="pending"))
    assert Ledger(repo).data["closed"] == "2026-12-13"
    resumed.close(key, state)
    final = Ledger(repo)
    assert final.data["floor"] == state["version"]
    assert final.data["closed"] == "2026-12-14"
    assert final.data["active"] is None
    with pytest.raises(Hold):
        final.reserve(entry, state["version"])
