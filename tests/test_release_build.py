import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from test_public_release import complete
from test_qualified_transfer import inputs

from aio_fleet import qualified_transfer as qt
from aio_fleet import release_build as rb

APP = "fastcrw-aio"
CONFIG = "sha256:" + "1" * 64
DISPATCH = {
    "GITHUB_EVENT_NAME": "workflow_dispatch",
    "GITHUB_REPOSITORY": rb.REPOSITORY,
    "GITHUB_REF": "refs/heads/main",
    "GITHUB_WORKFLOW_REF": f"{rb.REPOSITORY}/{rb.WORKFLOW}@refs/heads/main",
    "GITHUB_SHA": "a" * 40,
}


def test_exclusive_unprivileged_build_path():
    wf = Path(rb.WORKFLOW).read_text()
    parsed = yaml.safe_load(wf)
    assert set(parsed[True]) == {"workflow_dispatch"}
    assert set(parsed[True]["workflow_dispatch"]["inputs"]) == {"app", "reservation"}
    choice = parsed[True]["workflow_dispatch"]["inputs"]["app"]
    assert choice["default"] == "trial" and choice["type"] == "choice"
    assert choice["options"] == [*rb.TRIAL_APPS, *rb.APPS]
    assert parsed["permissions"] == {"contents": "read"}
    assert not any(
        value in wf
        for value in (
            "secrets.",
            "--push",
            "login-action",
            "environment:",
            "packages:",
            "id-token:",
            "continue-on-error",
            "actions/cache",
        )
    )
    jobs = parsed["jobs"]
    assert set(jobs) == {"plan", "build", "qualify"}
    assert "github.run_attempt == 1" in jobs["plan"]["if"]
    assert jobs["qualify"]["needs"] == ["plan", "build"]
    for job in jobs.values():
        assert "permissions" not in job
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch("[^@]+@[0-9a-f]{40}", step["uses"])
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False
            assert chr(36) + "{{" not in step.get("run", "")
    assert str(jobs["build"]).count("buildx build") == 1
    assert "repository" not in str(jobs["qualify"])
    assert (
        jobs["build"]["steps"][-1]["with"]["name"]
        == jobs["qualify"]["steps"][3]["with"]["name"]
    )
    assert all("if" not in step for step in jobs["qualify"]["steps"])
    assert "docker build" not in str(jobs["qualify"])
    for gate in (
        "capacity.py",
        "fastcrw_upgrade.py",
        "stateful.py",
        "gbrain-history.sh",
        "honcho-history.py",
        "fastcrw_probe",
    ):
        assert gate in str(jobs["qualify"])


def test_trial_is_never_a_release(monkeypatch):
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    monkeypatch.setattr(rb, "Ledger", lambda *_: pytest.fail("opened ledger"))
    rows = rb.plan("trial", "")["include"]
    assert len(rows) == 5 and all(r["key"] == r["version"] == "trial" for r in rows)
    assert all(r["sha"] == rb.TRIAL[r["app"]] for r in rows)
    for name in ("trial", "bad", *rb.APPS):
        with pytest.raises(rb.Hold):
            rb.plan(name, "0" * 64)


@pytest.mark.parametrize("field", DISPATCH)
@pytest.mark.parametrize("value", [None, "", "unexpected"])
@pytest.mark.parametrize("app", rb.APPS)
def test_incomplete_dispatch_holds_before_any_remote_read(
    monkeypatch, field, value, app
):
    def unexpected(*args):
        pytest.fail("unverified workflow attempted to read remote state")

    for key, expected in DISPATCH.items():
        monkeypatch.setenv(key, expected)
    if value is None:
        monkeypatch.delenv(field)
    else:
        monkeypatch.setenv(field, value)
    monkeypatch.setattr(rb, "tip", unexpected)
    monkeypatch.setattr(rb, "Ledger", unexpected)
    monkeypatch.setattr(rb, "policy", lambda: {"channels": {app: {"route": "sealed"}}})
    with pytest.raises(rb.Hold, match="Production build not enabled"):
        rb.plan(app, "0" * 64)


@pytest.mark.parametrize("app", rb.APPS)
def test_one_app_trial_uses_only_original_native_rows(monkeypatch, app):
    def unexpected(*args):
        pytest.fail("trial opened the release path")

    for name in ("Ledger", "tip", "policy"):
        monkeypatch.setattr(rb, name, unexpected)
    selector = "trial-" + app
    selected = rb.plan(selector, "")["include"]
    assert selected == [r for r in rb.plan("trial", "")["include"] if r["app"] == app]
    assert [r["arch"] for r in selected] == (
        ["amd64"] if app == APP else ["amd64", "arm64"]
    )
    assert all(
        r["sha"] == rb.TRIAL[app] and r["key"] == r["version"] == "trial"
        for r in selected
    )
    for invalid in (None, " ", "trial", "a" * 64):
        with pytest.raises(rb.Hold):
            rb.plan(selector, invalid)
    for invalid in (app, selector.upper(), selector + "/other", "trial-"):
        with pytest.raises(rb.Hold):
            rb.plan(invalid, "")


def source(app):
    repo, state = complete(app)
    for field in (
        "candidate",
        "receipts",
        "dockerhub",
        "ghcr",
        "stable_tags",
        "published_smoke",
        "github_release",
        "catalog_merge",
        "ca_feed",
    ):
        state.pop(field)
    claim = {"version": state["version"], "upstream_sha": state["upstream_sha"]}
    key = rb.transaction(claim)
    active = {
        "id": key,
        "claim": claim,
        "image": None,
        "verified": [],
        "records": {"source": {"state": state}},
    }
    return (
        repo,
        key,
        SimpleNamespace(
            repo=repo, data={"active": active}, head="a" * 40, _remote=lambda: "a" * 40
        ),
    )


@pytest.mark.parametrize("app", rb.APPS)
@pytest.mark.parametrize(
    "fault",
    [
        None,
        "busy",
        "stale",
        "key",
        "claim",
        "source",
        "build",
        "image",
        "write",
        "moved",
    ],
)
def test_only_the_checked_unconsumed_commit(monkeypatch, app, fault):
    repo, key, ledger = source(app)
    active = ledger.data["active"]
    state = active["records"]["source"]["state"]
    if fault == "busy":
        ledger.data["writer"] = {"run": 1}
    elif fault == "stale":
        ledger.head = "b" * 40
    elif fault == "key":
        key = "b" * 64
    elif fault == "claim":
        active["claim"]["version"] = "v9.9.9-aio.1"
    elif fault == "source":
        state["release_pr"]["allowed_diff"] = False
    elif fault == "build":
        active["records"]["build"] = {"run": "42"}
    elif fault == "image":
        active["image"] = {}
    elif fault == "write":
        active["verified"] = ["tag"]
    monkeypatch.setattr(
        rb,
        "tip",
        lambda r: "c" * 40 if fault == "moved" and r == repo.github_repo else "a" * 40,
    )
    if fault:
        with pytest.raises(rb.Hold):
            rb.stable(repo, key, ledger)
    else:
        assert rb.stable(repo, key, ledger) == state
        monkeypatch.setattr(
            rb, "Ledger", lambda repo: SimpleNamespace(**{**vars(ledger), "repo": repo})
        )
        monkeypatch.setattr(
            rb, "policy", lambda: {"channels": {app: {"route": "sealed"}}}
        )
        for k, v in DISPATCH.items():
            monkeypatch.setenv(k, v)
        rows = rb.plan(app, key)["include"]
        assert len(rows) == (1 if app == APP else 2)
        assert all(r["sha"] == state["main_sha"] and r["key"] == key for r in rows)
        monkeypatch.setenv("GITHUB_SHA", "b" * 40)
        with pytest.raises(rb.Hold, match="Production build not enabled"):
            rb.plan(app, key)
        monkeypatch.setenv("GITHUB_SHA", DISPATCH["GITHUB_SHA"])
        monkeypatch.setenv("GITHUB_REF", "refs/heads/test")
        with pytest.raises(rb.Hold):
            rb.plan(app, key)


def metrics(app=APP, config=CONFIG):
    phases = (
        ["install", "recreate"] if app == APP else ["install", "restore", "recreate"]
    )
    return [
        {
            **dict.fromkeys(rb.COUNTERS, 100),
            "app": app,
            "phase": phase,
            "image": config,
            "ram_mib": rb.RAM[app],
            "cpus": 1,
            "minimum_established": False,
            "workload_ms": [1.3] * 6,
        }
        for phase in phases
    ]


@pytest.mark.parametrize("app", rb.APPS)
@pytest.mark.parametrize(
    "fault",
    [
        None,
        "attempt",
        "missing",
        "wrong",
        "cpu",
        "empty",
        "too_much",
        "number",
        "claim",
    ],
)
def test_native_resource_facts(app, fault):
    data = metrics(app)
    if fault == "attempt":
        data[-1]["workload_ms"].pop()
    elif fault == "missing":
        data.pop()
    elif fault == "wrong":
        data[0]["image"] = "sha256:" + "0" * 64
    elif fault == "cpu":
        data[-1]["cpus"] = True
    elif fault == "empty":
        data[-1]["data_before"] = 0
    elif fault == "too_much":
        data[0]["peak_bytes"] = rb.RAM[app] * 1024**2 + 1
    elif fault == "number":
        data[0]["workload_ms"][2] = float("nan")
    elif fault == "claim":
        data[-1]["minimum_established"] = True
    if fault:
        with pytest.raises(rb.Hold):
            rb.validate_resources(app, CONFIG, data)
    else:
        rb.validate_resources(app, CONFIG, data)


@pytest.mark.parametrize("app", rb.APPS)
def test_both_runtime_reports_required(monkeypatch, app):
    doc = {
        "schema": 1,
        "app": app,
        "runtime": "1.0",
        "checks": [
            {"status": "pass", "name": k, "advice": "help"} for k in rb.REQUIRED[app]
        ],
    }
    calls = []

    def run(*cmd):
        calls.append(cmd[3:])
        return json.dumps(doc)

    monkeypatch.setattr(rb, "docker", run)
    rb.diagnostics(app, "container", ["canary"])
    assert calls == [("doctor", "--json"), ("diagnostics", "export")]
    doc["checks"][0]["status"] = "notice"
    with pytest.raises(rb.Hold):
        rb.diagnostics(app, "container", ["canary"])
    doc["checks"][0]["advice"] = "canary"
    with pytest.raises(rb.Hold, match="exposed"):
        rb.diagnostics(app, "container", ["canary"])


def test_rebuild_for_wrong_release_cannot_qualify(tmp_path):
    root = inputs(tmp_path, APP, ["amd64"])
    qt.assemble(
        root,
        tmp_path / "trial",
        APP,
        "42",
        "1",
        "f" * 40,
        source_sha=qt.FIXTURES[APP][0],
    )
    with pytest.raises(rb.Hold):
        qt.assemble(
            root, tmp_path / "wrong", APP, "42", "1", "f" * 40, source_sha="3" * 40
        )
