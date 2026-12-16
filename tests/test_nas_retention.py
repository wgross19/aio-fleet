"""A failed or interrupted staging cleanup cannot select a public backup."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_nas_archive import HEAD, SHA, Local, claim
from test_nas_release import RUN, material

from aio_fleet import nas_archive as nas
from aio_fleet import nas_release as local
from aio_fleet import nas_retention as retire
from aio_fleet import release_gate as gate
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold, immutable_tags


def closed_ledger(store, repo, key, policy, source, record):
    evidence = local.verify(repo, key, source, policy, SHA, HEAD, RUN, record)
    evidence["issuer"] = {
        "id": RUN,
        "path": gate.NAS_ARCHIVE,
        "attempt": 1,
        "fleet": SHA,
    }
    env = local.custody.bundle._document(store, evidence["envelope"])
    proof = local.custody.bundle._document(store, evidence["proof"])
    state = env["qualification"]
    tags = list(immutable_tags(state))
    initial = {k: v for k, v in source.items() if k not in ("state", "base")}
    origin = {**initial, "base": source["base"]}
    policy["channels"][repo.name]["activation"] = transaction(initial)
    records = {
        "source": source,
        "build": {"state": state, "index": env["index"], "custody": evidence},
        "evidence": evidence,
        "distribution": {
            "index": env["index"],
            "destinations": dict.fromkeys(retire.public.REGISTRIES, state["candidate"]),
        },
        "github_release": {
            "id": 3,
            "tag": state["version"],
            "source": state["main_sha"],
            "published_at": "2026-12-16T12:00:00Z",
        },
        "listing": {"feed": {"ok": True}, "catalog": {"ok": True}},
    }
    row = {
        "id": key,
        "claim": claim(source),
        "origin": origin,
        "records": records,
        "image": {
            "index": env["index"],
            "source": state["main_sha"],
            "platforms": state["candidate"],
            "previous": source["previous"],
            "tags": tags,
        },
        "verified": [
            r + "/" + t for r in retire.public.REGISTRIES for t in (*tags, "latest")
        ],
    }
    data = {
        "schema": 1,
        "repo": repo.github_repo,
        "initial": initial,
        "active": None,
        "last": row,
        "floor": state["version"],
        "closed": row["claim"]["closed"],
    }
    ledger = SimpleNamespace(
        repo=repo, data=data, head="9" * 40, _remote=lambda: "9" * 40
    )
    item = retire.public.subject(
        SimpleNamespace(repo=repo, data={**data, "active": row}), policy, key
    )
    records["smoke"] = {
        "subject": transaction(item),
        "run": {"path": gate.SMOKE, "attempt": 1},
        "receipts": {
            r + "-" + p.split("/")[1]: {
                "config": proof["facts"][p]["config"],
                "record": nas.digest((r + p).encode()),
            }
            for r in retire.public.REGISTRIES
            for p in state["candidate"]
        },
    }
    return ledger


class Backups:
    def __init__(self, channel):
        self.app = channel["app"]
        self.deeps = 0
        self.rows = [
            {
                "release": {
                    "tag": tag,
                    "digest": digest,
                    "at": f"2026-12-{16 - i}T12:00:00Z",
                    "github_id": 3 - i,
                },
                "version": "backup-" + str(i),
                "sha256": str(i) * 64,
                "bytes": 100,
                "objects": 10,
            }
            for i, (tag, digest) in enumerate(
                [
                    (channel["release"]["tag"], channel["index"]),
                    ("v1.1.1-aio.1", channel["previous"]),
                    ("v1.1.0-aio.1", "sha256:" + "7" * 64),
                ]
            )
        ]

    def check(self, deep=False):
        self.deeps += int(deep)
        return deepcopy(self.rows)


def fixture(tmp_path, monkeypatch):
    store, repo, key, policy, source, record, _ = material(tmp_path, monkeypatch)
    ledger = closed_ledger(store, repo, key, policy, source, record)
    worker = Local()
    channel = retire.closed(ledger, policy)
    assert (
        nas.stage(worker, store, repo, key, channel["receipt"]["inventory"])
        == channel["receipt"]
    )
    backups = Backups(channel)
    clean = EvidenceStore(tmp_path / "clean")
    plan = retire.prepare(ledger, policy, worker, clean, backups)
    return ledger, policy, worker, backups, plan


def test_retire_only_one_closed_reservation_across_interruption(tmp_path, monkeypatch):
    ledger, policy, worker, backups, plan = fixture(tmp_path, monkeypatch)
    deleted = []

    def remove(Bucket, Key, VersionId):
        assert (
            Bucket == nas.BUCKET
            and worker.rows[Key]["VersionId"] == VersionId == plan["versions"][Key]
        )
        assert Key.startswith(nas._prefix(ledger.repo.name, ledger.data["last"]["id"]))
        deleted.append(Key)
        del worker.rows[Key]
        if len(deleted) == 3:
            raise OSError("lost response")

    worker.delete_object = remove
    unrelated = {
        "releases/fastcrw-aio/" + "9" * 64 + ".tar": {},
        nas._prefix("honcho-aio", "b" * 64) + "inventory": {},
    }
    worker.rows.update(unrelated)
    token = transaction(plan)
    with pytest.raises(OSError):
        retire.retire(ledger, policy, worker, plan, token, backups)
    assert len(deleted) == 3
    result = retire.retire(ledger, policy, worker, plan, token, backups)
    assert result["retained"] == 3 and backups.deeps == 3
    assert set(deleted) == plan["versions"].keys() and deleted[-1].endswith(
        "/inventory"
    )
    assert worker.rows == unrelated
    assert result == retire.retire(ledger, policy, worker, plan, token, backups)


def test_retention_holds_on_any_changed_boundary(tmp_path, monkeypatch):
    ledger, policy, worker, backups, plan = fixture(tmp_path, monkeypatch)
    worker.delete_object = lambda **kw: pytest.fail("deleted before checking")
    token = transaction(plan)

    def reject():
        with pytest.raises(Hold):
            retire.retire(ledger, policy, worker, plan, token, backups)

    last = ledger.data["last"]
    channel = retire.closed(ledger, policy)
    for obj, key, value in (
        (ledger.data, "active", last),
        (ledger.data, "writer", {"run": 99}),
        (ledger.data, "floor", "v4.0.0-aio.1"),
        (last["records"], "rollback", {}),
        (last["records"]["smoke"], "subject", "b" * 64),
        (last["records"]["smoke"]["receipts"], "ghcr-amd64", {}),
        (last["records"]["listing"], "catalog", None),
        (last["records"]["github_release"], "source", "2" * 40),
        (last["records"]["evidence"], "versions", "sha256:" + "5" * 64),
        (backups.rows[0], "version", "new"),
        (backups.rows[0]["release"], "github_id", 123),
        (backups.rows[1]["release"], "digest", "sha256:" + "e" * 64),
        (backups.rows[2]["release"], "tag", backups.rows[0]["release"]["tag"]),
        (worker.rows[next(iter(worker.rows))], "VersionId", "replaced"),
        (policy["channels"][channel["app"]], "route", "hold"),
    ):
        with monkeypatch.context() as ctx:
            ctx.setitem(obj, key, value)
            reject()
    with monkeypatch.context() as ctx:
        ctx.setattr(ledger, "_remote", lambda: HEAD)
        reject()
    with monkeypatch.context() as ctx:
        ctx.setattr(backups, "rows", backups.rows[:2])
        reject()
    fake = deepcopy(plan)
    fake["versions"]["releases/" + channel["app"] + "/other.tar"] = "old"
    for reviewed in (token, transaction(fake)):
        with pytest.raises(Hold):
            retire.retire(ledger, policy, worker, fake, reviewed, backups)
    del worker.rows[nas._prefix(channel["app"], channel["reservation"]) + "inventory"]
    reject()


def test_no_cleanup_plan_for_different_public_runtime(tmp_path, monkeypatch):
    ledger, policy, worker, backups, _ = fixture(tmp_path, monkeypatch)
    receipts = ledger.data["last"]["records"]["smoke"]["receipts"]
    for receipt in receipts.values():
        receipt["config"] = "sha256:" + "a" * 64
    with pytest.raises(Hold, match="Public smoke configuration"):
        retire.prepare(
            ledger, policy, worker, EvidenceStore(tmp_path / "other"), backups
        )


def test_new_read_only_plan_after_empty_selection(tmp_path, monkeypatch):
    ledger, policy, worker, backups, original = fixture(tmp_path, monkeypatch)
    old_head = ledger.head
    token = transaction(original)
    deleted = []

    def remove(Bucket, Key, VersionId):
        assert Bucket == nas.BUCKET and original["versions"][Key] == VersionId
        del worker.rows[Key]
        deleted.append(Key)
        if len(deleted) == 2:
            raise TimeoutError("lost acknowledgement")

    worker.delete_object = remove
    with pytest.raises(TimeoutError):
        retire.retire(ledger, policy, worker, original, token, backups)
    ledger.head = "8" * 40
    ledger._remote = lambda: ledger.head
    # Protected reserve records an empty window without replacing last.
    ledger.data.update(closed="2026-12-15", empty="a" * 64)
    assert retire.closed(ledger, policy)["head"] == ledger.head
    with pytest.raises(Hold):
        retire.retire(ledger, policy, worker, original, token, backups)
    retained = EvidenceStore(tmp_path / "clean")

    def fresh(name, *, head=old_head, approved=token, plan=original, archive=retained):
        return retire.replan(
            ledger,
            policy,
            worker,
            EvidenceStore(tmp_path / name),
            backups,
            prior_head=head,
            prior_plan=plan,
            prior_token=approved,
            recovered=archive,
        )

    with pytest.raises(Hold):
        fresh("bad-head", head=ledger.head)
    with pytest.raises(Hold):
        fresh("unapproved", approved="e" * 64)
    with pytest.raises(Hold):
        fresh("missing-copy", archive=EvidenceStore(tmp_path / "empty"))
    altered = deepcopy(original)
    altered["versions"][deleted[0]] = "replacement"
    with pytest.raises(Hold):
        fresh("resigned", plan=altered, approved=transaction(altered))
    with monkeypatch.context() as patch:
        patch.setitem(backups.rows[1], "version", "replacement")
        with pytest.raises(Hold):
            fresh("changed-backup")
    with monkeypatch.context() as patch:
        patch.setitem(worker.rows[next(iter(worker.rows))], "VersionId", "unexpected")
        with pytest.raises(Hold):
            fresh("staged-drift")
    with monkeypatch.context() as patch:
        patch.setattr(worker, "fault", "bytes")
        with pytest.raises(Hold):
            fresh("corrupt")
    assert len(deleted) == 2
    updated = fresh("fresh")
    assert updated["channel"] != original["channel"]
    assert updated["versions"] == original["versions"]
    assert updated["window"] == original["window"]
    with pytest.raises(Hold):
        retire.retire(ledger, policy, worker, updated, token, backups)
    assert (
        retire.retire(ledger, policy, worker, updated, transaction(updated), backups)[
            "retained"
        ]
        == 3
    )
    assert len(deleted) == len(original["versions"])
    assert deleted[-1].endswith("/inventory") and not worker.rows


def test_no_unexplained_selection_cursor(tmp_path, monkeypatch):
    ledger, policy, *_ = fixture(tmp_path, monkeypatch)
    for day, marker in (
        ("2026-12-13", "a" * 64),
        ("2026-12-15", None),
        ("2026-12-15", "garbage"),
        ("2026-12-99", "c" * 64),
    ):
        ledger.data.update(closed=day, empty=marker)
        with pytest.raises(Hold):
            retire.closed(ledger, policy)
