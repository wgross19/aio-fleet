"""Local Git remotes test fencing without GitHub or registry credentials."""

from datetime import UTC, datetime, timedelta

import pytest
from test_promotion import example
from test_release_ledger import setup

from aio_fleet.promotion import Hold, immutable_tags, reconcile
from aio_fleet.release_ledger import Ledger
from aio_fleet.release_owner import REPOSITORY, WORKFLOW, own

FLEET = "1" * 40
AUTH = {"run": 42, "attempt": 1, "fleet": FLEET, "authorized": lambda: True}


def remote(**changes):
    return {
        "id": 42,
        "run_attempt": 1,
        "repository": {"full_name": REPOSITORY},
        "path": WORKFLOW,
        "head_branch": "main",
        "head_sha": FLEET,
        "status": "completed",
        "event": "workflow_dispatch",
        "conclusion": "failure",
        "updated_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
        **changes,
    }


def test_duplicate_worker_and_identical_replay(tmp_path, monkeypatch):
    args = example()
    ledger, entry = setup(tmp_path, monkeypatch, args)
    stale = Ledger(ledger.repo)
    pin = ("sha256:" + "b" * 64, 111)
    with own(ledger, **AUTH) as owner:
        key = owner.reserve(entry, args["state"]["version"])
        for client in (stale, Ledger(ledger.repo)):
            with pytest.raises(Hold), own(client, **AUTH):
                pytest.fail("overlap")
        with pytest.raises(Hold, match="Missing prior"):
            owner.bind(key, "evidence", {"envelope": list(pin)})
        for phase in ("source", "build"):
            owner.bind(key, phase, {"id": 42})
        owner.bind(key, "evidence", {"envelope": list(pin)})
        assert owner.approves(ledger.repo.name, key, pin)
        assert not owner.approves(ledger.repo.name, key, (pin[0], 112))
        assert not owner.approves("unknown", key, pin)
        with pytest.raises(Hold, match="differs"):
            owner.bind(key, "build", {"id": 43})
    assert not owner.held()
    with own(Ledger(ledger.repo), **{**AUTH, "run": 43}) as other:
        assert other.reserve(entry, args["state"]["version"]) == key
        other.bind(key, "build", {"id": 42})
        assert other.approves(ledger.repo.name, key, pin)
        with pytest.raises(Hold):
            owner.bind(key, "build", {"id": 42})


def test_stopped_writer_needs_explicit_recovery(tmp_path, monkeypatch):
    ledger, entry = setup(tmp_path, monkeypatch, example())
    with pytest.raises(TimeoutError), own(ledger, **AUTH) as owner:
        key = owner.reserve(entry, "v1.2.3-aio.1")
        raise TimeoutError()
    assert not owner.held()
    new = Ledger(ledger.repo)
    request = {**AUTH, "run": 99, "recover": new.head, "read_run": lambda *_: remote()}
    for kw in (
        {"recover": None},
        {"recover": "1" * 40},
        {"read_run": None},
        {"run": 42},
    ):
        with pytest.raises(Hold), own(new, **{**request, **kw}):
            pytest.fail("unsafe recovery")
    for override in (
        {"head_sha": "3" * 40},
        {"status": "in_progress"},
        {"event": "push"},
        {"id": 66},
        {"path": ".github/workflows/other.yml"},
        {"run_attempt": 2},
        {"conclusion": None},
        {"head_branch": "topic"},
        {"repository": {"full_name": "other/repo"}},
        {"updated_at": datetime.now(UTC).isoformat()},
    ):
        with (
            pytest.raises(Hold),
            own(
                new,
                **{
                    **request,
                    "read_run": lambda *_, override=override: remote(**override),
                },
            ),
        ):
            pytest.fail("unverified prior publisher")
    with own(new, **request) as next_owner:
        assert next_owner.reserve(entry, "v1.2.3-aio.1") == key
    with pytest.raises(Hold), own(Ledger(new.repo), **request):
        pytest.fail("stale recovery")
    assert Ledger(new.repo).data["writer"] is None


def test_revoked_and_divergent_state_fail_closed(tmp_path, monkeypatch):
    ledger, entry = setup(tmp_path, monkeypatch, example())
    for kw in (
        {"run": True},
        {"attempt": 0},
        {"fleet": "A" * 40},
        {"authorized": lambda: 1},
    ):
        with pytest.raises(Hold), own(ledger, **{**AUTH, **kw}):
            pytest.fail("invalid owner")
    with pytest.raises(Hold, match="ownership"), own(ledger, **AUTH) as owner:
        owner.reserve(entry, "v1.2.3-aio.1")
        someone = Ledger(ledger.repo)
        someone._save({**someone.data, "unexpected": 1})
        assert not owner.held()
    assert Ledger(ledger.repo).data["writer"]["run"] == 42


@pytest.mark.parametrize("after", range(1, 9))
def test_full_tag_recovery_after_each_write(after):
    args = example()
    state = args["state"]
    store = args["registry"]

    def checkpoint(*_):
        if len(store.moves) == after:
            raise TimeoutError

    with pytest.raises(TimeoutError):
        reconcile(**{**args, "checkpoint": checkpoint}, full_tags=True)
    reconcile(**args, full_tags=True)
    assert store.moves == [
        name + ":" + tag
        for tag in (*immutable_tags(state), "latest")
        for name in ("first", "second")
    ]


@pytest.mark.parametrize("tag", ["v1.2.3", "sha-" + "a" * 40, "v1.2.3-aio.1"])
def test_stop_on_existing_unexpected_alias(tag):
    args = example()
    args["registry"].data["second:" + tag] = b"other"
    with pytest.raises(Hold, match="conflict"):
        reconcile(**args, full_tags=True)
    assert not args["registry"].moves


def test_full_set_required_to_close(tmp_path, monkeypatch):
    args = example()
    ledger, entry = setup(tmp_path, monkeypatch, args)
    state = args["state"]
    args.pop("repo")
    args.pop("checkpoint")
    key = ledger.reserve(entry, state["version"])
    ledger.distribute(key, **args, full_tags=True)
    head = ledger.head
    active = ledger.data["active"]
    assert len(active["verified"]) == 8
    active["verified"].pop()
    with pytest.raises(Hold):
        ledger.close(key, state)
    fresh = Ledger(ledger.repo)
    assert fresh.head == head
    fresh.close(key, state)
    assert Ledger(ledger.repo).data["last"]["id"] == key
