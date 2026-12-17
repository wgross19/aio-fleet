"""Exercise real local ledger pushes. All remote reads are synthetic."""

import json
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from test_release_chain import BASE, MAIN, setup
from test_release_dispatch import APP, FLEET, ROOT, initial, inputs
from test_release_gate import settings
from test_release_owner import remote

from aio_fleet import release_controller as control
from aio_fleet import release_dispatch as dispatch
from aio_fleet import release_retirement as retire
from aio_fleet.journal import git, transaction
from aio_fleet.promotion import Hold, immutable_tags
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_ledger import Ledger, validate_retired
from aio_fleet.release_owner import own

RUN = 97


@pytest.fixture
def channel(tmp_path, monkeypatch):
    case = setup()
    state = case.collect()
    inventory = initial(case.entry)
    latest = b"known latest"
    inventory["indexes"]["latest"] = digest(latest)
    inventory["previous"] = dict.fromkeys(("ghcr", "dockerhub"), digest(latest))
    policy = settings()
    policy["channels"][APP]["activation"] = transaction(inventory)
    location = {**inventory, "base": BASE}
    git("init", "--bare", str(tmp_path / "remote"))
    monkeypatch.chdir(tmp_path)
    git("init")
    git("remote", "add", "origin", str(tmp_path / "remote"))
    ledger = Ledger(case.repo)
    ledger.seed(inventory["floor"], inventory["closed"], initial=inventory)
    with own(ledger, run=51, attempt=1, fleet=FLEET, authorized=lambda: True) as owner:
        key = owner.reserve(case.entry, state["version"], origin=location)
        owner.bind(key, "source", {**location, "state": state})
    data = SimpleNamespace(
        entry=case.entry,
        repo=case.repo,
        ledger=ledger,
        doc=policy,
        key=key,
        state=state,
        origin=location,
        reads=[],
        published={},
        github={},
        checked=[],
        app=MAIN,
        fleet=FLEET,
    )
    root = "/repos/" + case.repo.github_repo
    floor = inventory["floor"]
    data.github["/releases/tags/" + floor] = dict(
        tag_name=floor, draft=False, prerelease=False
    )
    data.github["/git/ref/tags/" + floor] = {"ref": "refs/tags/" + floor}

    def github(token, method, path, payload=None, *, missing=False):
        assert token == "fixture" and method == "GET" and payload is None
        assert path.startswith(root + "/")
        route = path.removeprefix(root)
        data.checked.append(route)
        return data.github.get(route) if missing else data.github[route]

    def read(client, image):
        data.reads.append(image)
        if image in data.published:
            return data.published[image]
        if image.endswith(":latest"):
            return latest
        return None

    monkeypatch.setenv("GH_TOKEN", "fixture")
    monkeypatch.setattr(dispatch.api, "request", github)
    monkeypatch.setattr(control.origin.Anonymous, "read", read)
    monkeypatch.setattr(control.origin, "validate", lambda *a: None)
    monkeypatch.setattr(control.chain, "refresh", lambda *a: None)
    monkeypatch.setattr(control.chain, "collect", lambda *a: deepcopy(state))
    monkeypatch.setattr(
        control.chain,
        "tip",
        lambda repo: data.fleet if repo == control.REPOSITORY else data.app,
    )
    monkeypatch.setattr(control, "gate", lambda *a, **k: (policy, FLEET, RUN))
    return data


def prepare(c):
    return retire.prepare(c.ledger, c.doc, FLEET, c.key)


def execute(c, pin):
    return retire.execute(c.ledger, c.doc, FLEET, RUN, c.key, pin)


def test_real_dispatch_preserves_history_and_reopens_window(channel, monkeypatch):
    c = channel
    head = c.ledger.head
    before = c.ledger.data
    req = {**inputs("retire"), "RESERVATION": c.key}
    for k, v in req.items():
        monkeypatch.setenv(k, v)
    out = Path("output")
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(
        dispatch, "load_manifest", lambda _: SimpleNamespace(repo=lambda _: c.repo)
    )
    monkeypatch.setattr(dispatch.api, "ledger_access", lambda _: nullcontext())
    monkeypatch.setattr(dispatch, "drained", lambda _: None)
    gates = []

    def gate(app, workflow, purpose, *, approved):
        gates.append((app, workflow, purpose, approved))
        return c.doc, FLEET, RUN

    monkeypatch.setattr(dispatch.guard, "gate", gate)
    dispatch.main("preflight")
    approved = dict(line.split("=") for line in out.read_text().splitlines())
    assert approved["head"] == head == c.ledger._remote()
    assert len(set(c.reads)) == 8 and len(set(c.checked)) == 4
    monkeypatch.setenv("REVIEWED_HEAD", head)
    monkeypatch.setenv("REVIEWED_PIN", approved["pin"])
    dispatch.main("control")
    assert gates == [(APP, dispatch.WORKFLOW, "control", b) for b in (False, True)]
    assert len(c.reads) == 24 and len(c.checked) == 12
    fresh = Ledger(c.repo)
    after = fresh.data
    assert after["active"] is after["writer"] is None
    assert {**before, "active": None, "retired": after["retired"]} == after
    receipt = after["retired"][c.key]
    review = receipt["review"]
    assert receipt["run"] == RUN
    assert receipt["pin"] == approved["pin"] == transaction(review)
    assert review["source"] == MAIN and review["base"] == BASE
    assert review["floor"] == before["floor"]
    assert review["reservation"] == c.key and review["ledger"] == head
    assert json.loads(git("show", head + ":release.json")) == before
    parent = fresh.head
    for _ in range(3):
        parent = git("cat-file", "-p", parent).splitlines()[1].removeprefix("parent ")
    assert parent == head
    assert dispatch.summary(fresh, c.doc)["retired"] == [c.key]
    with pytest.raises(Hold, match="Ledger changed"):
        dispatch.main("control")
    with pytest.raises(Hold, match="Stale writer"):
        c.ledger._save(before)
    with pytest.raises(Hold, match="rewrite"):
        fresh._save(before)
    with pytest.raises(Hold, match="retired"):
        fresh.reserve(c.entry, c.state["version"], origin=c.origin)
    with pytest.raises(Hold, match="Retired"):
        fresh.reserve(c.entry, c.state["version"], origin={**c.origin, "base": MAIN})
    replacement = {**c.origin, "base": "f" * 40}
    new = fresh.reserve(c.entry, c.state["version"], origin=replacement)
    assert new != c.key and Ledger(c.repo).data["retired"] == after["retired"]
    with pytest.raises(Hold, match="Retired"):
        fresh._save({**fresh.data, "active": before["active"]})
    with pytest.raises(Hold, match="Retired"):
        fresh._save(
            {
                **fresh.data,
                "active": {
                    **fresh.data["active"],
                    "records": before["active"]["records"],
                },
            }
        )
    with pytest.raises(Hold, match="Retired|source-only"):
        retire.prepare(fresh, c.doc, FLEET, c.key)


def test_release_control_only_and_no_editor_access():
    workflow = yaml.safe_load((ROOT / dispatch.WORKFLOW).read_text())
    jobs = workflow["jobs"]
    job = jobs["control"]
    assert job["environment"] == "release-control"
    env = job["steps"][-1]["env"]
    assert "retire" not in env["FLEET_EDITOR_KEY"]
    assert "inputs.operation != 'retire'" in env["FLEET_EDITOR_INSTALLATION"]
    assert "inputs.operation == 'promote'" in jobs["promote"]["if"]
    assert "inputs.operation == 'rollback'" in jobs["rollback"]["if"]
    base = inputs("retire")
    for field, value in {
        "QUALIFICATION": "{}",
        "RECOVERY_HEAD": BASE,
        "RESERVATION": "",
        "ROLLBACK_TO": digest(b"old"),
        **dict.fromkeys(dispatch.PR_IDS, "123"),
    }.items():
        with pytest.raises(Hold):
            dispatch.request({**base, field: value})


def test_all_irreversible_or_unknown_phases_block_even_when_empty(channel):
    c = channel
    data = deepcopy(c.ledger.data)
    for phase in (
        "build",
        "evidence",
        "distribution",
        "smoke",
        "github_release",
        "listing",
        "rollback",
        "restored",
        "future",
    ):
        c.ledger.data = deepcopy(data)
        c.ledger.data["active"]["records"][phase] = {}
        with pytest.raises(Hold, match="source-only"):
            prepare(c)
    for change in (
        {"records": {}},
        {"image": {}},
        {"verified": ["ghcr/latest"]},
        {"future": None},
        {"id": "a" * 64},
        {"verified": None},
    ):
        c.ledger.data = deepcopy(data)
        c.ledger.data["active"].update(change)
        with pytest.raises(Hold, match="source-only"):
            prepare(c)
    for change in (
        {"floor": "v1.0.1-aio.1"},
        {"closed": "2026-12-10"},
        {"active": None},
        {"writer": {}},
        {"writer": {"run": 1}},
        {"future": {}},
    ):
        c.ledger.data = {**deepcopy(data), **change}
        with pytest.raises(Hold):
            prepare(c)
    assert not c.reads and not c.checked


def test_no_partial_publication_or_missing_access(channel, monkeypatch):
    c = channel
    prepare(c)
    assert {x.rpartition(":")[2] for x in c.reads} == {
        "latest",
        *immutable_tags(c.state),
    }
    for ref in set(c.reads):
        c.published = {ref: b"different"}
        with pytest.raises(Hold, match="already visible|latest"):
            prepare(c)
    c.published.clear()
    v = c.state["version"]
    tag = "/git/ref/tags/" + v
    release = "/releases/tags/" + v
    c.github[tag] = {"ref": "refs/tags/" + v, "object": {"type": "commit", "sha": MAIN}}
    with pytest.raises(Hold, match="Tag without"):
        prepare(c)
    del c.github[tag]
    c.github[release] = {"draft": False}
    with pytest.raises(Hold, match="Public release"):
        prepare(c)
    del c.github[release]
    monkeypatch.setattr(retire.listing, "release", lambda *a, **k: {"id": 123})
    with pytest.raises(Hold, match="GitHub release"):
        prepare(c)
    monkeypatch.setattr(retire.listing, "release", lambda *a, **k: None)

    def unavailable(*args):
        raise Hold("Offline")

    monkeypatch.setattr(control.origin.Anonymous, "read", unavailable)
    with pytest.raises(Hold, match="Offline"):
        prepare(c)


def test_fresh_review_and_exact_live_tips_required(channel, monkeypatch):
    c = channel
    approved = transaction(prepare(c))
    with pytest.raises(Hold, match="approval"):
        execute(c, "0" * 64)
    c.app = BASE
    with pytest.raises(Hold, match="authority"):
        execute(c, approved)
    c.app = MAIN
    c.fleet = BASE
    with pytest.raises(Hold, match="authority"):
        execute(c, approved)
    c.fleet = FLEET
    monkeypatch.setattr(
        control.chain, "collect", lambda *a: {**c.state, "changed": True}
    )
    with pytest.raises(Hold, match="Signed source"):
        execute(c, approved)
    assert c.ledger.head == c.ledger._remote()


def test_interrupted_or_racing_retirement_keeps_a_fence(channel, monkeypatch):
    c = channel
    approved = transaction(prepare(c))
    before = c.ledger.data["active"]
    read = control.origin.Anonymous.read

    def racing(client, ref):
        if c.ledger.data["writer"] and not ref.endswith(":latest"):
            return b"appeared after approval"
        return read(client, ref)

    monkeypatch.setattr(control.origin.Anonymous, "read", racing)
    with pytest.raises(Hold, match="already visible"):
        execute(c, approved)
    stopped = Ledger(c.repo)
    assert stopped.data["writer"]["run"] == RUN
    assert stopped.data["active"] == before and "retired" not in stopped.data
    with pytest.raises(Hold, match="unoccupied"):
        retire.prepare(stopped, c.doc, FLEET, c.key)


def test_lost_reply_after_save_requires_separate_recovery(channel, monkeypatch):
    c = channel
    pin = transaction(prepare(c))
    original = c.ledger._save

    def lose_reply(value):
        original(value)
        if value.get("retired"):
            raise TimeoutError

    monkeypatch.setattr(c.ledger, "_save", lose_reply)
    with pytest.raises(TimeoutError):
        execute(c, pin)
    stopped = Ledger(c.repo)
    assert stopped.data["active"] is None and stopped.data["writer"]["run"] == RUN
    history = stopped.data["retired"]
    assert history[c.key]["pin"] == pin
    with pytest.raises(Hold):
        retire.execute(stopped, c.doc, FLEET, RUN, c.key, pin)
    recovery = control.inspect(stopped, c.doc, "recover", "", None, None)
    monkeypatch.setattr(control, "gate", lambda *a, **k: (c.doc, FLEET, RUN + 1))
    monkeypatch.setattr(control, "http_json", lambda *_: remote(id=RUN, head_sha=FLEET))
    control.control(
        stopped,
        c.doc,
        FLEET,
        RUN + 1,
        "recover",
        "",
        None,
        None,
        stopped.head,
        control.review_pin(recovery),
    )
    current = Ledger(c.repo)
    assert current.data["writer"] is current.data["active"] is None
    assert current.data["retired"] == history
    with pytest.raises(Hold, match="source-only"):
        retire.prepare(current, c.doc, FLEET, c.key)


def test_reentry_needs_a_new_tip_and_a_complete_preview(channel, monkeypatch):
    c = channel
    execute(c, transaction(prepare(c)))
    data = Ledger(c.repo).data
    monkeypatch.setattr(control, "discover", lambda *a: deepcopy(c.entry["plan"]))
    monkeypatch.setattr(control, "resolve_github_tarball_sha", lambda *a: "b" * 64)
    now = datetime(2026, 12, 15, 1, 0, tzinfo=control.EASTERN)
    with pytest.raises(Hold, match="Retired"):
        control.select(c.repo, data, now)
    c.app = "8" * 40
    monkeypatch.setattr(control.chain, "preview", lambda *a: {"base": MAIN})
    with pytest.raises(Hold, match="replacement"):
        control.select(c.repo, data, now)

    def incomplete(*args):
        raise ValueError("Unknown or stale release metadata")

    monkeypatch.setattr(control.chain, "preview", incomplete)
    with pytest.raises(ValueError, match="stale"):
        control.select(c.repo, data, now)
    monkeypatch.setattr(control.chain, "preview", lambda *a: {"base": c.app})
    plan, version, replacement = control.select(c.repo, data, now)
    assert plan == c.entry and version == c.state["version"]
    assert replacement == {**c.origin, "base": c.app}


def test_low_level_retirement_cannot_alter_the_window_or_change_proof(channel):
    c = channel
    review = prepare(c)
    before = c.ledger.data
    receipt = {"review": review, "pin": transaction(review), "run": RUN}
    history = {c.key: receipt}
    with pytest.raises(Hold, match="Cannot drop"):
        c.ledger._save({**before, "active": None})
    with pytest.raises(Hold, match="transition"):
        c.ledger._save({**before, "active": None, "retired": history})
    with own(c.ledger, run=RUN, attempt=1, fleet=FLEET, authorized=lambda: True) as owner:
        with pytest.raises(Hold, match="Cannot drop"):
            owner.save(None)
        allowed = {**c.ledger.data, "active": None, "retired": history}
        for k, v in (("floor", c.state["version"]), ("closed", c.entry["closed"])):
            with pytest.raises(Hold, match="transition"):
                c.ledger._save({**allowed, k: v})
        for field, value in (
            ("snapshot", "0" * 64),
            ("ledger", BASE),
            ("floor", "v0.1.0-aio.1"),
        ):
            forged = {**review, field: value}
            changed = {**receipt, "review": forged, "pin": transaction(forged)}
            with pytest.raises(Hold, match="snapshot"):
                c.ledger._save({**allowed, "retired": {c.key: changed}})
    assert Ledger(c.repo).data == before


def test_receipt_tampering_or_replay_is_rejected(channel):
    c = channel
    review = prepare(c)
    data = deepcopy(c.ledger.data)
    data["retired"] = {
        c.key: {"review": review, "pin": transaction(review), "run": RUN}
    }
    with pytest.raises(Hold, match="Retired"):
        validate_retired(data)
    data["active"] = None
    validate_retired(data)
    for edit in (
        {"pin": "f" * 64},
        {"run": True},
        {"review": {**review, "source": BASE}},
        {"review": {}},
        {"extra": "unexpected"},
    ):
        changed = deepcopy(data)
        changed["retired"][c.key].update(edit)
        with pytest.raises(Hold, match="retirement"):
            validate_retired(changed)
