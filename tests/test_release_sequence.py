"""Disposable Git history, miniature verified OCI graph and in-memory services."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import pytest
import test_field_evidence as fields
import yaml
from test_production_publish import APP, FLEET, fixture, setup_authority
from test_release_gate import inputs
from test_release_listing import Releases

from aio_fleet import registry_transport as transport
from aio_fleet import release_sequence as seq
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold
from aio_fleet.release_ledger import Ledger

BASE = "2" * 40
XML = APP + ".xml"


def reviews(plan):
    _, data = inputs()
    run = data["/actions/runs/42"]
    run["repository"].update(full_name=seq.REPOSITORY)
    run.update(
        id=plan["run"],
        head_sha=FLEET,
        head_repository=run["repository"],
        display_title=f"promote / {plan['app']} / {plan['reservation']}",
        created_at=fields.NOW.isoformat(),
        workflow_id=123,
    )
    data["/actions/workflows/production-publish.yml"] = {
        "id": 123,
        "state": "active",
        "path": seq.WORKFLOW,
    }
    data["/actions/runs/42/approvals"][0]["comment"] = "approve " + transaction(plan)
    return data, lambda url: data[
        url.removeprefix(seq.chain.github(seq.REPOSITORY)).replace(
            "/runs/52", "/runs/42"
        )
    ]


@pytest.mark.parametrize(
    "fault",
    [
        "",
        "purpose",
        "rejected",
        "wrong owner",
        "attempt",
        "old controller",
        "cancelled",
        "admin",
        "unscoped",
        "extra decision",
        "future",
        "early",
        "expired",
        "wrong workflow",
        "workflow disabled",
        "foreign head",
        "different operation",
        "different owner",
        "combined approval",
    ],
)
def test_live_review(fault, monkeypatch):
    now = fields.NOW
    monkeypatch.setattr(seq.publish, "current_time", lambda: now)
    plan = {
        "run": 42,
        "fleet": FLEET,
        "purpose": "fixture",
        "app": APP,
        "reservation": "a" * 64,
        "window": seq.deadlines(now.isoformat(), now.isoformat()),
    }
    data, read = reviews(plan)
    run = data["/actions/runs/42"]
    approvals = data["/actions/runs/42/approvals"]
    if fault == "future":
        run["created_at"] = (now + timedelta(seconds=1)).isoformat()
    if fault == "early":
        run["created_at"] = (now - timedelta(seconds=1)).isoformat()
    if fault == "expired":
        now += timedelta(days=7)
    if fault == "wrong workflow":
        run["workflow_id"] += 1
    if fault == "workflow disabled":
        data["/actions/workflows/production-publish.yml"]["state"] = "disabled_manually"
    if fault == "foreign head":
        run["head_repository"] = {**run["repository"], "full_name": "any/fork"}
    if fault == "different operation":
        run["display_title"] = "status / fastcrw-aio / "
    if fault == "different owner":
        run["actor"]["login"] = "other"
    if fault == "combined approval":
        approvals[0]["environments"].append({"name": "other", "id": 5})
    if fault == "purpose":
        plan["purpose"] = "other"
    if fault == "rejected":
        approvals[0]["state"] = "rejected"
    if fault == "wrong owner":
        approvals[0]["user"]["id"] += 1
    if fault == "attempt":
        run["run_attempt"] = 2
    if fault == "old controller":
        run["head_sha"] = "c" * 40
    if fault == "cancelled":
        run.update(status="completed", conclusion="cancelled")
    if fault == "admin":
        data["/environments/registry-publish"]["can_admins_bypass"] = True
    if fault == "unscoped":
        approvals[0].pop("comment")
    if fault == "extra decision":
        approvals.append(approvals[0])
    if fault:
        with pytest.raises(Hold):
            seq.decision(plan, read)
    else:
        seq.decision(plan, read)


def setup(tmp_path, monkeypatch):
    original = fields.setup

    def with_assets(*args):
        repo, source, proof = original(*args)
        source["state"]["catalog_assets"] = {
            XML: {"before": "1" * 40, "after": "2" * 40}
        }
        return repo, source, proof

    monkeypatch.setattr(fields, "setup", with_assets)
    f = fixture(tmp_path, monkeypatch)
    setup_authority(monkeypatch, f)
    f.run = 52
    tip = seq.chain.tip
    monkeypatch.setattr(
        seq.chain, "tip", lambda name: BASE if name == seq.chain.CATALOG else tip(name)
    )
    monkeypatch.setattr(seq.catalog, "protection", lambda base: None)
    monkeypatch.setattr(seq.catalog, "edits", lambda *a: {XML: b"xml"})
    monkeypatch.setattr(seq.dispatch, "drained", lambda app: None)
    monkeypatch.setattr(seq.guard, "gate", lambda *a, **kw: (f.config, FLEET, f.run))
    f.plan = seq.prepare(f.ledger, f.config, FLEET, f.run, f.key, f.report)
    assert transaction(f.plan) in seq.summary(f.ledger, f.report, f.plan)
    assert f.plan["receipt"] == transaction(f.row)
    f.data, read = reviews(f.plan)
    check = seq.decision
    monkeypatch.setattr(seq, "decision", lambda plan: check(plan, read))
    return f


def test_before_promotion_no_effect_on_drift(tmp_path, monkeypatch):
    f = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(
        seq.publish, "publish", lambda *args: pytest.fail("unexpected publication")
    )

    def advance(plan, report, role="registry"):
        seq.advance(f.ledger, f.config, plan, report, role=role, store=f.store)

    for field in f.plan:
        with pytest.raises(Hold):
            advance({**f.plan, field: None}, f.report)
    with pytest.raises(Hold):
        advance(f.plan, {**f.report, "index": "sha256:" + "3" * 64})
    with pytest.raises(Hold):
        advance(f.plan, f.report, "control")
    with pytest.raises(Hold):
        seq.protected_step(f.repo, f.plan, f.report, seq.Next("finish", "a" * 64))
    f.ledger.data["writer"] = {"run": 51}
    with pytest.raises(Hold):
        advance(f.plan, f.report)
    f.ledger.data["writer"] = None
    f.data["/actions/runs/42/approvals"] = []
    with pytest.raises(Hold):
        advance(f.plan, f.report)
    assert Ledger(f.repo).head == f.plan["head"]


def fake_registries(f, monkeypatch, *, timeout=False):
    writes = []
    with f.old[0].open(f.old[4], f.old[5]) as stream:
        prior = stream.read()
    registries = {
        host: {
            "latest": prior,
            f.source["floor"]: prior,
            **{
                "sha256:" + p.name: p.read_bytes()
                for p in (f.old[0].root / "objects").iterdir()
            },
        }
        for host in transport.HOSTS
    }

    class Memory:
        def __init__(self, host, path, grants, guard):
            self.host = host
            self.objects = registries[host]
            self.guard = guard

        def read(self, tag):
            return self.objects.get(tag)

        def put_manifest(self, tag, body, media):
            assert self.guard()
            self.objects[tag] = self.objects[transport.digest(body)] = body
            if media == transport.INDEX:
                writes.append((self.host, tag))
                if timeout and len(writes) == 7:
                    raise TimeoutError("lost first latest acknowledgement")

        def put_blob(self, path):
            self.objects[path.name] = path.read_bytes()

        def verify_blob(self, path):
            assert self.objects[path.name] == path.read_bytes()

        def verify_object(self, key, size):
            assert (
                transport.digest(self.objects[key]) == key
                and len(self.objects[key]) == size
            )

    monkeypatch.setattr(transport, "Endpoint", Memory)

    return registries, writes


def test_delivery_and_delayed_ca(tmp_path, monkeypatch):
    f = setup(tmp_path, monkeypatch)
    registries, writes = fake_registries(f, monkeypatch)

    def step(role="control", smoke=None):
        return seq.advance(
            Ledger(f.repo),
            f.config,
            f.plan,
            f.report,
            role=role,
            smoke=smoke,
            store=f.store if role == "registry" else None,
        ).operation

    @contextmanager
    def access(doc):
        assert doc == f.config
        yield

    monkeypatch.setattr(seq.dispatch.api, "ledger_access", access)
    monkeypatch.setattr(
        seq.dispatch, "store", lambda: seq.EvidenceStore(tmp_path / "staged-again")
    )

    def wake():
        return seq.resume(f.repo, f.plan, f.report)

    def authorized():
        expected = wake()
        return seq.protected_step(
            f.repo, f.plan, f.report, expected, smoke=expected.smoke
        ).operation

    assert authorized() == "promote"
    for registry in registries.values():
        assert transport.digest(registry["latest"]) == f.index
    monkeypatch.setattr(seq.public, "observe", lambda *a: None)
    monkeypatch.setattr(
        seq.publish, "publish", lambda *a: pytest.fail("repeated promotion")
    )
    assert step() == "await-smoke"
    monkeypatch.setattr(
        seq.dispatch.smoke,
        "collect",
        lambda repo, item, fleet, run: {
            "subject": transaction(item),
            "run": {"id": run, "attempt": 1, "path": seq.guard.SMOKE, "fleet": fleet},
            "receipts": {"ghcr-amd64": {}, "dockerhub-amd64": {}},
        },
    )
    with pytest.raises(Hold):
        step(smoke=41)
    poll = seq.discover_smoke
    runs = []

    def read(url):
        return {"total_count": len(runs), "workflow_runs": deepcopy(runs)}

    monkeypatch.setattr(seq, "discover_smoke", lambda plan: poll(plan, read))
    assert wake() == seq.Next("request-smoke", transaction(seq.smoke_request(f.plan)))
    runs.append(smoke_run(f.plan))
    assert wake() == seq.Next("await-smoke", smoke=53)
    runs[0].update(status="completed", conclusion="success")
    assert authorized() == "verify-smoke"
    github = Releases(f.repo, seq.listing.expected(f.repo, f.entry, f.state))
    release = seq.listing.release
    monkeypatch.setattr(
        seq.listing,
        "release",
        lambda repo, w, call=github, **kw: release(repo, w, call, **kw),
    )
    monkeypatch.setattr(
        seq.listing, "prior_releases", lambda r: [f.state["version"], f.source["floor"]]
    )

    @contextmanager
    def editor(repo, guard, *, release_only=False):
        guard()
        assert release_only == (repo == f.repo.github_repo)
        yield github

    monkeypatch.setattr(seq.listing.api, "editor", editor)
    assert authorized() == "release"
    assert github.writes == 1
    status = []
    monkeypatch.setattr(
        seq,
        "proposal",
        lambda plan: [("catalog-pr", None), ("merge-catalog", 3), ("finish", 3)][
            len(status)
        ],
    )

    def create(*a):
        status.append("created")
        return 3, "a" * 40

    def merge(*a):
        status.append("merged")
        return "b" * 40

    monkeypatch.setattr(seq.catalog, "create", create)
    monkeypatch.setattr(seq.listing.api, "merge", merge)
    assert authorized() == "catalog-pr"
    proof = {
        "number": 3,
        "base": BASE,
        "files": {XML: seq.digest(b"wrong")},
        "merged_at": "2026-12-16T00:00:00Z",
    }
    monkeypatch.setattr(seq.catalog, "inspect", lambda *a, **kw: deepcopy(proof))
    with pytest.raises(Hold):
        step()
    assert status == ["created"]
    proof["files"] = f.plan["catalog"]["changes"]
    assert authorized() == "merge-catalog"

    def pending(*args):
        raise seq.PendingScan("pending")

    monkeypatch.setattr(seq.chain, "assets", lambda *a: {})
    monkeypatch.setattr(seq.listing.feed, "verify", pending)
    head = Ledger(f.repo).head
    assert wake().operation == wake().operation == "await-scan"
    assert Ledger(f.repo).head == head

    def failed(*a):
        raise Hold("wrong icon")

    monkeypatch.setattr(seq.listing.feed, "verify", failed)
    with pytest.raises(Hold, match="wrong icon"):
        step()
    assert Ledger(f.repo).head == head
    monkeypatch.setattr(
        seq.listing.feed, "verify", lambda *a: {"updated": 3, "listing": "exact"}
    )
    assert authorized() == "finish"
    assert wake().operation == "closed"
    assert len(writes) == 8
    assert Ledger(f.repo).data["floor"] == f.state["version"]
    assert status == ["created", "merged"] and github.writes == 1
    assert len(f.data["/actions/runs/42/approvals"]) == 1


def smoke_run(plan):
    run = deepcopy(reviews(plan)[0]["/actions/runs/42"])
    run.update(
        id=53,
        path=seq.guard.SMOKE,
        display_title=f"Public pulls / {plan['app']} / {plan['reservation']}",
    )
    return run


def test_smoke_discovery_is_only_a_hint():
    plan = {"run": 52, "fleet": FLEET, "app": APP, "reservation": "a" * 64}
    title = yaml.safe_load(Path(seq.guard.SMOKE).read_text())["run-name"]
    assert (
        title
        == "Public pulls / ${{ inputs.app || 'trial' }} / ${{ inputs.reservation }}"
    )
    original = smoke_run(plan)

    def poll(rows, count=None):
        def read(url):
            assert "/actions/workflows/release-smoke.yml/runs?" in url and FLEET in url
            return {
                "total_count": len(rows) if count is None else count,
                "workflow_runs": rows,
            }

        return seq.discover_smoke(plan, read)

    assert (
        poll([{**original, "display_title": "Public pulls / trial / "}]).operation
        == "request-smoke"
    )
    with pytest.raises(Hold):
        poll([original], 2)
    with pytest.raises(Hold):
        poll([original, original])
    for bad in (
        {"id": 52},
        {"run_attempt": 2},
        {"event": "pull_request"},
        {"path": seq.WORKFLOW},
        {"status": "completed", "conclusion": "failure"},
        {"head_sha": "c" * 40},
    ):
        with pytest.raises(Hold):
            poll([{**original, **bad}])


def test_partial_transfer_requires_separate_fenced_recovery(tmp_path, monkeypatch):
    from test_release_owner import remote

    f = setup(tmp_path, monkeypatch)
    registries, writes = fake_registries(f, monkeypatch, timeout=True)
    with pytest.raises(TimeoutError):
        seq.advance(
            f.ledger, f.config, f.plan, f.report, role="registry", store=f.store
        )
    stopped = Ledger(f.repo)
    assert stopped.data["writer"]["run"] == 52
    assert stopped.data["active"]["records"]["build"]["custody"] == f.row
    assert len(writes) == 7 and len(stopped.data["active"]["verified"]) == 6
    with pytest.raises(Hold):
        seq.resume(f.repo, f.plan, f.report)
    assert len(writes) == 7
    # Existing manually reviewed recovery path. Never clear the writer by hand.
    f.run = 54
    monkeypatch.setattr(
        seq.publish.control, "http_json", lambda url: remote(id=52, head_sha=FLEET)
    )

    def recover(head):
        return seq.publish.publish(
            stopped,
            f.config,
            FLEET,
            f.run,
            f.key,
            f.report,
            head,
            f.plan["receipt"],
            f.store,
        )

    with pytest.raises(Hold):
        recover(f.plan["head"])
    assert f.index in recover(stopped.head)
    assert len(writes) == len(set(writes)) == 8
    assert all(
        transport.digest(reg["latest"]) == f.index for reg in registries.values()
    )
    assert Ledger(f.repo).data["active"]["records"]["evidence"] == f.row
    assert Ledger(f.repo).data["writer"] is None


def test_expired_unbound_evidence_cannot_start_transfer(tmp_path, monkeypatch):
    f = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(
        seq.publish, "current_time", lambda: fields.NOW + timedelta(hours=73)
    )
    with pytest.raises(Hold):
        seq.resume(f.repo, f.plan, f.report)
    assert Ledger(f.repo).head == f.plan["head"]


@pytest.mark.parametrize("merged", [False, True])
def test_catalog_waits_for_a_real_validator_and_holds_on_failure(merged):
    key = "a" * 64
    plan = {"reservation": key, "catalog": {"base": BASE}}
    head = "3" * 40
    merge_sha = "4" * 40
    expected = merge_sha if merged else head
    branch = seq.catalog.api.branch(seq.catalog.branch_key(key, BASE), "catalog")
    check = {
        "name": "validate-catalog",
        "app": {"id": seq.catalog.api.ACTIONS},
        "head_sha": expected,
        "status": "queued",
        "conclusion": None,
    }

    def read(url):
        if url.endswith("git/ref/heads/main"):
            return {"object": {"type": "commit", "sha": BASE}}
        if "/pulls?" in url:
            assert branch in url
            return [
                {
                    "head": {"ref": branch, "sha": head},
                    "base": {"sha": BASE},
                    "state": "closed" if merged else "open",
                    "merged_at": "date" if merged else None,
                    "merge_commit_sha": merge_sha if merged else None,
                    "number": 3,
                }
            ]
        assert f"/commits/{expected}/check-runs?" in url
        return {"check_runs": [check], "total_count": 1}

    assert seq.proposal(plan, read) == (
        "await-catalog-push" if merged else "await-catalog-pr",
        3,
    )
    check.update(status="completed", conclusion="failure")
    with pytest.raises(Hold):
        seq.proposal(plan, read)
    check.update(conclusion="success")
    assert seq.proposal(plan, read) == ("finish" if merged else "merge-catalog", 3)
    check["app"]["id"] += 1
    with pytest.raises(Hold):
        seq.proposal(plan, read)
