import json
import subprocess
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from test_release_chain import BASE, MAIN, sample, setup
from test_release_gate import settings
from test_release_owner import remote

from aio_fleet import poll, workflow_jobs
from aio_fleet import publisher_policy as routing
from aio_fleet import release_controller as rc
from aio_fleet import release_dispatch as rd
from aio_fleet.journal import git, transaction
from aio_fleet.promotion import Hold
from aio_fleet.release_ledger import Ledger

APP = "fastcrw-aio"
FLEET = "c" * 40
KEY = "d" * 64
ROOT = Path(__file__).parents[1]
PREVIOUS = "sha256:" + "1" * 64


def inputs(op):
    return {
        "OPERATION": op,
        "APP": APP,
        "QUALIFICATION": json.dumps({"build_run": "123", "reservation": KEY})
        if op == "promote"
        else "",
        "RESERVATION": KEY if op in rd.VERSIONED else "",
        "RECOVERY_HEAD": BASE if op == "recover" else "",
        "ROLLBACK_TO": PREVIOUS if op == "rollback" else "",
        **{key: "123" if op in required else "" for key, required in rd.PR_IDS.items()},
    }


def test_permissions_and_input_contract():
    text = (ROOT / rd.WORKFLOW).read_text()
    doc = yaml.safe_load(text)
    assert set(doc[True]) == {"workflow_dispatch"}
    ops = doc[True]["workflow_dispatch"]["inputs"]["operation"]
    assert ops["default"] == "status"
    assert set(ops["options"]) == rd.OBSERVE | rd.VERSIONED | rc.PREPARE
    assert doc["permissions"] == {"actions": "read", "contents": "read"}
    jobs = doc["jobs"]
    assert set(jobs) == {"preflight", "control", "promote", "rollback", "gbrain-review"}
    assert "inputs.operation != 'rollback'" in jobs["control"]["if"]
    assert "inputs.operation == 'rollback'" in jobs["rollback"]["if"]
    assert jobs["rollback"]["permissions"] == {
        **doc["permissions"],
        "packages": "write",
    }
    assert "FLEET_EDITOR" not in str(jobs["rollback"])
    assert jobs["rollback"]["steps"][-1]["env"] == jobs["promote"]["steps"][-1]["env"]
    assert "aws" not in str(jobs["rollback"]).lower()
    assert not any(
        b in str(jobs["preflight"])
        for b in ("secrets.", "environment", "packages", "id-token")
    )
    for name, role in (
        ("control", "release-control"),
        ("promote", "registry-publish"),
        ("rollback", "registry-publish"),
    ):
        job = jobs[name]
        assert job["environment"] == role
        assert job["needs"] == (
            ["preflight", "gbrain-review"] if name == "promote" else "preflight"
        )
        assert job["concurrency"] == {
            "group": "aio-fleet-publish-$" + "{{ inputs.app }}",
            "queue": "max",
            "cancel-in-progress": False,
        }
        assert "needs.preflight.outputs.pin != ''" in job["if"]
        for step in job["steps"][:-1]:
            assert "secrets." not in str(step)
    assert all(
        word not in text
        for word in ("ARCHIVE_CONFIG", "aws", "id-token", "archive_run", "nas-receipt")
    )
    assert jobs["promote"]["steps"][-2]["run"].endswith("release_dispatch stage")
    assert jobs["promote"]["steps"][-2]["env"] == {"GH_TOKEN": "${{ github.token }}"}
    for job in jobs.values():
        assert job["steps"][0]["with"] == {"persist-credentials": False}
        assert "--require-hashes" in job["steps"][2]["run"]
        assert all(
            len(step["uses"].split("@")[1]) == 40
            for step in job["steps"]
            if "uses" in step
        )
    assert "packages" not in str(jobs["control"]) and "DOCKERHUB" not in str(
        jobs["control"]
    )
    assert "FLEET_EDITOR" not in str(jobs["promote"])
    assert jobs["promote"]["permissions"] == {
        **doc["permissions"],
        "packages": "write",
    }
    step = jobs["promote"]["steps"][-1]
    assert step["run"].endswith("release_dispatch transfer")
    assert set(step["env"]) == {
        "GH_TOKEN",
        "FLEET_LEDGER_PRIVATE_KEY",
        "FLEET_DOCKERHUB_USERNAME",
        "FLEET_DOCKERHUB_TOKEN",
    }
    assert all(
        word not in text
        for word in (
            "docker build",
            "docker login",
            "pull_request",
            "checkout app",
            "DOCKERHUB_PUBLISH_TOKEN",
        )
    )


@pytest.mark.parametrize("op", sorted(rd.OBSERVE | rd.VERSIONED | rc.PREPARE))
def test_selector_contract(op):
    data = inputs(op)
    assert rd.request(data).op == op
    for name in (
        "APP",
        "OPERATION",
        "RESERVATION",
        "QUALIFICATION",
        *rd.PR_IDS,
        "RECOVERY_HEAD",
        "ROLLBACK_TO",
    ):
        with pytest.raises(Hold):
            rd.request({**data, name: "untrusted"})
        if data[name]:
            with pytest.raises(Hold):
                rd.request({**data, name: ""})


@pytest.mark.parametrize(
    "status", ["pending", "waiting", "in_progress", "requested", "queued"]
)
@pytest.mark.parametrize("job", ["manual-registry-publish", "poll-registry-publish"])
def test_no_superseded_writer(status, job):
    busy = True

    def read(url):
        if url.endswith("/jobs?per_page=100"):
            return {
                "total_count": 1,
                "jobs": [
                    {
                        "status": status if busy else "completed",
                        "name": job + " (" + APP + " / aio / " + BASE + ")",
                    }
                ],
            }
        rows = (
            [{"id": 22, "path": ".github/workflows/control-plane.yml"}]
            if "?status=" + status + "&" in url
            else []
        )
        return {"total_count": len(rows), "workflow_runs": rows}

    with pytest.raises(Hold, match="Competing"):
        rd.drained(APP, read)
    rd.drained("gbrain-aio", read)
    busy = False
    rd.drained(APP, read)
    with pytest.raises(Hold, match="drained"):
        rd.drained(APP, lambda _: {"total_count": 55, "workflow_runs": []})


@pytest.mark.parametrize("route", ["legacy", "hold", "sealed", "unknown"])
def test_isolate_managed_routes(route, tmp_path, monkeypatch):
    repo, _, _ = sample()
    doc = rd.policy()
    doc["channels"][APP] = {"route": route}
    (tmp_path / "production.json").write_text(json.dumps(doc))
    monkeypatch.setattr(
        routing, "__file__", str(tmp_path / "src/aio_fleet/publisher_policy.py")
    )
    monkeypatch.setattr(poll, "_main_sha", lambda _: BASE)
    monkeypatch.setattr(poll, "_commit_changed_paths", lambda *_: ["Dockerfile"])
    (target,) = poll.poll_targets(SimpleNamespace(repos={APP: repo}), include_prs=False)
    assert target.check_mode == "full" and target.publish == (route == "legacy")
    assert target.publish_components == (("aio",) if route == "legacy" else ())
    result = SimpleNamespace(blocked=False, updates_available=True, strategy="pr")
    monkeypatch.setattr(workflow_jobs, "_upstream_result_from_dict", lambda *_: result)
    monkeypatch.setattr(
        workflow_jobs,
        "create_or_update_upstream_pr",
        lambda *a, **k: {"action": "made"},
    )
    (row,) = workflow_jobs._append_upstream_monitor_actions(
        repo, [{"repo": APP, "results": [{}]}]
    )
    if route == "legacy":
        routing.require_legacy(APP)
        assert row["actions"] == [{"action": "made"}]
    else:
        with pytest.raises(ValueError, match="disabled"):
            routing.require_legacy(APP)
        assert row["actions"][0]["reason"] == "protected-release-channel"


def initial(entry):
    previous = entry["plan"]["previous"]
    return {
        "app": APP,
        "closed": "2026-12-11",
        "floor": previous[0],
        "versions": previous,
        "indexes": dict.fromkeys(["latest", *previous], PREVIOUS),
        "previous": dict.fromkeys(["ghcr", "dockerhub"], PREVIOUS),
        "history": {k: {"linux/amd64": PREVIOUS} for k in previous},
    }


def test_catch_up_and_first_eligible_minute(monkeypatch):
    repo, entry, _ = sample()
    inventory = initial(entry)
    data = {**inventory, "initial": inventory, "active": None}

    def now(minute):
        return datetime(2026, 12, 15, 0, minute, tzinfo=rc.EASTERN)

    assert rc.select(repo, data, now(36)) is None
    assert rc.select(repo, {**data, "closed": "2026-12-14"}, now(37)) is None
    with pytest.raises(Hold):
        rc.select(repo, {**data, "active": 1}, now(37))
    with pytest.raises(Hold):
        rc.select(repo, {**data, "closed": "2026-12-15"}, now(37))
    monkeypatch.setattr(rc.origin, "validate", lambda *_: None)
    monkeypatch.setattr(rc, "discover", lambda *a: deepcopy(entry["plan"]))
    monkeypatch.setattr(rc, "resolve_github_tarball_sha", lambda *_: "b" * 64)
    monkeypatch.setattr(rc.chain, "refresh", lambda *a: None)
    monkeypatch.setattr(rc.chain, "tip", lambda *_: BASE)
    monkeypatch.setattr(rc.chain, "generate", lambda *a: None)
    assert rc.select(repo, data, now(37)) == (
        entry,
        "v1.2.3-aio.1",
        {**inventory, "base": BASE},
    )
    empty = {**entry["plan"], "candidate": None}
    monkeypatch.setattr(rc, "discover", lambda *a: deepcopy(empty))
    assert rc.select(repo, data, now(37))[1:] == (None, None)
    changed = iter([empty, entry["plan"]])
    monkeypatch.setattr(rc, "discover", lambda *a: next(changed))
    with pytest.raises(Hold, match="Window"):
        rc.select(repo, data, now(37))


def test_real_bootstrap_reserve_bind_and_recover(tmp_path, monkeypatch):
    c = setup()
    inventory = initial(c.entry)
    doc = settings()
    doc["channels"][APP]["activation"] = transaction(inventory)
    verified = c.collect()
    monkeypatch.setattr(
        rc.chain, "tip", lambda r: FLEET if r == rc.REPOSITORY else MAIN
    )
    monkeypatch.setattr(rc.origin, "initial", lambda repo: inventory)
    monkeypatch.setattr(rc.origin, "validate", lambda *a: None)
    monkeypatch.setattr(rc.chain, "refresh", lambda *a: None)
    monkeypatch.setattr(rc.chain, "collect", lambda *a: verified)
    monkeypatch.setattr(rc, "gate", lambda *a, **k: (doc, FLEET, run))
    choice = (c.entry, verified["version"], {**inventory, "base": BASE})
    monkeypatch.setattr(rc, "select", lambda *a: choice)
    subprocess.run(["git", "init", "--bare", str(tmp_path / "origin")], check=True)
    cwd = tmp_path / "worker"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    git("init")
    git("remote", "add", "origin", str(tmp_path / "origin"))
    run = 80

    def do(op, key="", recover="", expected=None):
        nonlocal run
        run += 1
        ledger = Ledger(c.repo)
        req = rd.Request(APP, op, key, recover, 1, 2, None)
        plan = rd.preflight(ledger, doc, FLEET, req)
        return rc.control(
            ledger, doc, FLEET, run, op, key, 1, 2, recover, expected or plan
        )

    assert "inventory" in do("bootstrap")
    with pytest.raises(Hold, match="Existing"):
        do("bootstrap")
    with pytest.raises(Hold, match="selection changed"):
        do("reserve", expected="e" * 64)
    stopped = Ledger(c.repo)
    assert stopped.data["writer"]["run"] == run
    assert "writer" in stopped.data
    with pytest.raises(Hold):
        do("reserve")
    with pytest.raises(Hold):
        do("recover", recover=BASE)
    monkeypatch.setattr(
        rc,
        "http_json",
        lambda *_: remote(id=stopped.data["writer"]["run"], head_sha=FLEET),
    )
    assert "retired" in do("recover", recover=stopped.head)
    key = do("reserve").split()[-1]
    ledger = Ledger(c.repo)
    assert ledger.data["active"]["origin"] == choice[2]
    assert ledger.data["active"]["claim"]["origin"] == transaction(choice[2])
    assert MAIN in do("bind-source", key)
    data = Ledger(c.repo).data
    assert data["active"]["records"]["source"]["state"] == verified
    assert data["floor"] == inventory["floor"] and not data["writer"]
    with pytest.raises(Hold):
        do("bind-source", key)


def test_head_pins_and_review_change(monkeypatch):
    base = ("source", BASE, {"Dockerfile": b"abc"}, "message", None)
    assert rc.review_pin(base) != rc.review_pin(
        (*base[:2], {"Dockerfile": b"def"}, *base[3:])
    )
    req = rd.request(inputs("source-pr"))
    ledger = SimpleNamespace(head=BASE, data={})
    monkeypatch.setenv("REVIEWED_HEAD", BASE)
    monkeypatch.setenv("REVIEWED_PIN", KEY)
    assert rd.check_approval(ledger, req) == KEY
    ledger.head = MAIN
    with pytest.raises(Hold):
        rd.check_approval(ledger, req)


@pytest.mark.parametrize(
    "old,job,blocked",
    [
        (True, None, True),
        (True, "control-plane", True),
        (False, "control-plane", False),
        (False, "poll-check (gbrain-aio / main)", False),
        (True, "manual-registry-publish", True),
        (False, "publish / unknown", True),
        (True, "poll-registry-publish (gbrain-aio / aio / fixture)", False),
        (True, "manual-registry-publish (fastcrw-aio / aio / fixture)", True),
    ],
)
def test_matrix_expansion_and_ambiguous_queue(monkeypatch, old, job, blocked):
    monkeypatch.setenv("GITHUB_SHA", FLEET)

    def read(url):
        if url.endswith("/runs/105/jobs?per_page=100"):
            rows = [] if job is None else [{"status": "queued", "name": job}]
            return {"total_count": len(rows), "jobs": rows}
        assert "/actions/workflows/control-plane.yml/runs?" in url
        rows = (
            [
                {
                    "id": 105,
                    "head_sha": BASE if old else FLEET,
                    "path": ".github/workflows/control-plane.yml",
                }
            ]
            if "?status=queued&" in url
            else []
        )
        return {"total_count": len(rows), "workflow_runs": rows}

    if blocked:
        with pytest.raises(Hold):
            rd.drained(APP, read)
    else:
        rd.drained(APP, read)


def test_observing_legacy_does_not_clear_or_require_a_drained_queue(
    monkeypatch, capsys
):
    repo, _, _ = sample()
    for method in ("check_root", "check_context", "main_rules", "environment"):
        monkeypatch.setattr(rd.guard, method, lambda *args: None)
    doc = rd.policy()
    doc["channels"][repo.name] = {"route": "legacy"}
    monkeypatch.setattr(rd, "policy", lambda: doc)
    monkeypatch.setattr(
        rd, "Ledger", lambda repo: SimpleNamespace(repo=repo, data=None, head=None)
    )

    def busy(app):
        raise Hold("internal state")

    monkeypatch.setattr(rd, "drained", busy)
    rd.observe(repo, rd.request(inputs("status")))
    text = capsys.readouterr().out
    assert "Hold cutover" in text and "internal state" not in text


def test_gbrain_protected_job():
    jobs = yaml.safe_load((ROOT / rd.WORKFLOW).read_text())["jobs"]
    review = jobs["gbrain-review"]
    assert review["environment"] == "release-control"
    assert review["needs"] == "preflight"
    assert review["permissions"] == {"contents": "read", "actions": "read"}
    assert "secrets." not in str(review)
    assert "inputs.operation == 'promote' && inputs.app == 'gbrain-aio'" in review["if"]
    assert (
        review["steps"][-1]["run"]
        == "python -P -m aio_fleet.release_dispatch migration"
    )
    assert review["outputs"] == {"decision": "${{ steps.plan.outputs.decision }}"}
    assert review["env"] == {
        k: jobs["promote"]["env"][k] for k in ("REVIEWED_HEAD", "REVIEWED_PIN")
    }
    assert (
        jobs["promote"]["env"]["GBRAIN_DECISION"]
        == "${{ needs.gbrain-review.outputs.decision }}"
    )
    condition = jobs["promote"]["if"]
    for clause in (
        "github.run_attempt == 1",
        "!cancelled()",
        "needs.preflight.result == 'success'",
        f"inputs.app == 'gbrain-aio' && inputs.reservation == '{rd.GB_RESERVATION}' && needs.gbrain-review.result == 'success' && needs.gbrain-review.outputs.decision != ''",
        f"(inputs.app != 'gbrain-aio' || inputs.reservation != '{rd.GB_RESERVATION}') && needs.gbrain-review.result == 'skipped'",
    ):
        assert clause in condition


def migration_fixture(monkeypatch, tmp_path):
    values = dict(
        inputs("promote"),
        APP="gbrain-aio",
        RESERVATION=rd.GB_RESERVATION,
        QUALIFICATION=json.dumps(
            {"build_run": "123", "reservation": rd.GB_RESERVATION}
        ),
        REVIEWED_HEAD=BASE,
        REVIEWED_PIN=KEY,
        GITHUB_OUTPUT=str(tmp_path / "output"),
    )
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GBRAIN_DECISION", raising=False)
    calls = []

    def gate(app, workflow, purpose, *, approved):
        assert (app, workflow, purpose) == ("gbrain-aio", rd.WORKFLOW, "read")
        calls.append(("registry", approved))
        return {"controller": {"environment": 42}}, FLEET, 88

    monkeypatch.setattr(rd.guard, "gate", gate)
    monkeypatch.setattr(
        rd.guard,
        "environment",
        lambda name, identifier, run: calls.append((name, identifier, run)),
    )
    monkeypatch.setattr(rd, "drained", lambda app: None)
    monkeypatch.setattr(
        rd,
        "Ledger",
        lambda repo: SimpleNamespace(head=BASE, data={}, _remote=lambda: BASE),
    )
    monkeypatch.setattr(rd, "preflight", lambda *args: KEY)
    monkeypatch.setattr(
        rd.api, "ledger_access", lambda *args: pytest.fail("unexpected write access")
    )
    monkeypatch.setattr(rd, "store", lambda: pytest.fail("unexpected stage"))
    return calls


def test_gbrain_readonly_review(monkeypatch, tmp_path):
    calls = migration_fixture(monkeypatch, tmp_path)
    rd.main("migration")
    assert calls == [("registry", False), ("release-control", 42, 88)]
    req = rd.request(rd.os.environ)
    expected = rd.migration_pin(req, FLEET, 88, BASE, KEY)
    assert (tmp_path / "output").read_text() == f"decision={expected}\n"
    monkeypatch.setenv("GBRAIN_DECISION", expected)
    for stage in ("stage", "transfer"):
        rd.migration_gate(stage, req, {"controller": {"environment": 42}}, FLEET, 88)
        assert calls[-1] == ("release-control", 42, 88)
    monkeypatch.setattr(rd, "preflight", lambda *args: "a" * 64)
    with pytest.raises(Hold, match="inventory or ledger changed"):
        rd.main("migration")
    assert (tmp_path / "output").read_text() == f"decision={expected}\n"


@pytest.mark.parametrize("app", ["honcho-aio", "fastcrw-aio"])
def test_review_unavailable_elsewhere(monkeypatch, tmp_path, app):
    calls = migration_fixture(monkeypatch, tmp_path)
    monkeypatch.setenv("APP", app)
    with pytest.raises(Hold, match="dispatch stage"):
        rd.main("migration")
    assert not calls


@pytest.mark.parametrize("stage", ["stage", "transfer"])
@pytest.mark.parametrize(
    "fault", ["missing", "run", "ledger", "fleet", "pin", "report", "key"]
)
def test_missing_or_reused_decision(monkeypatch, tmp_path, stage, fault):
    calls = migration_fixture(monkeypatch, tmp_path)
    if fault != "missing":
        env = dict(rd.os.environ)
        if fault == "report":
            env["QUALIFICATION"] = env["QUALIFICATION"].replace("123", "124")
        if fault == "key":
            env["RESERVATION"] = "e" * 64
            env["QUALIFICATION"] = env["QUALIFICATION"].replace(
                rd.GB_RESERVATION, env["RESERVATION"]
            )
        stale = rd.migration_pin(
            rd.request(env),
            "f" * 40 if fault == "fleet" else FLEET,
            89 if fault == "run" else 88,
            "f" * 40 if fault == "ledger" else BASE,
            "f" * 64 if fault == "pin" else KEY,
        )
        monkeypatch.setenv("GBRAIN_DECISION", stale)
    with pytest.raises(Hold, match="protected GBrain migration decision"):
        rd.main(stage)
    assert calls == [("registry", True), ("release-control", 42, 88)]
