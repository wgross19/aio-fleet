from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from aio_fleet import qualification_run as q

T = q.Target("gbrain-aio", "a" * 64, "b" * 40, "c" * 40, "d" * 40)


def row(scope="build", ident=100, target=T, **kwargs):
    workflow, title, _ = target.job(scope, None if scope == "build" else 100)
    return {
        "id": ident,
        "path": workflow,
        "display_title": title,
        "head_sha": target.fleet,
        "head_branch": "main",
        "event": "workflow_dispatch",
        "run_attempt": 1,
        "repository": {"id": q.hosted.FLEET_ID},
        "head_repository": {"id": q.hosted.FLEET_ID},
        "actor": {"id": q.hosted.OWNER},
        "triggering_actor": {"id": q.hosted.OWNER},
        "status": "completed",
        "conclusion": "success",
    } | kwargs


@pytest.fixture
def service(monkeypatch):
    runs = {q.native.WORKFLOW: [], q.lab.WORKFLOW: []}
    calls = []

    def request(token, method, path, payload=None):
        assert token == "fake"
        for wf, rows in runs.items():
            root = f"/repos/{q.REPOSITORY}/actions/workflows/{Path(wf).name}"
            if path.startswith(root + "/runs?") and method == "GET":
                return {"total_count": len(rows), "workflow_runs": rows}
            if path == root + "/dispatches" and method == "POST":
                assert payload["ref"] == "main"
                calls.append((wf, payload["inputs"]))
                return {}
        pytest.fail("Unexpected API endpoint")

    monkeypatch.setattr(q, "current", lambda app, key: replace(T, app=app, key=key))
    monkeypatch.setattr(q, "github_token", lambda: "fake")
    monkeypatch.setattr(q.release_api, "request", request)
    monkeypatch.setattr(
        q,
        "Ledger",
        lambda repo: SimpleNamespace(
            head=T.ledger, data={"active": {"records": {"source": {}}}}
        ),
    )
    monkeypatch.setattr(
        q,
        "inspect_run",
        lambda *a: (
            {
                "reservation": T.key,
                "source": T.source,
                "build_run": "100",
                "index": "sha256:" + "0" * 64,
                "platforms": {},
            },
            [],
        ),
    )
    monkeypatch.setattr(
        q.lab,
        "review",
        lambda key, build, runs, *, archives: {
            "key": key,
            "build": build,
            "runs": runs,
        },
        raising=False,
    )
    return runs[q.native.WORKFLOW], runs[q.lab.WORKFLOW], calls


def test_resume_without_rebuilding_or_replaying_success(service, tmp_path):
    builds, labs, calls = service
    assert q.step(T, tmp_path) == (None, None) and not calls
    for _ in range(2):
        assert q.step(T, tmp_path, execute=True) == (None, None)
    assert calls == [(q.native.WORKFLOW, {"app": T.app, "reservation": T.key})]
    builds.append(row(status="queued", conclusion=None))
    assert q.step(T, tmp_path, execute=True) == (None, None)
    assert len(calls) == 1
    builds[0] = row()
    assert q.step(T, tmp_path, execute=True) == (100, None)
    assert calls[1:] == [
        (q.lab.WORKFLOW, {"scope": scope, "build_run": "100", "reservation": T.key})
        for scope in ("matrix", "checks")
    ]
    labs.extend([row("matrix", 101), row("checks", 102, conclusion="failure")])
    for retry in ((), (101,)):
        with pytest.raises(q.Hold):
            q.step(T, tmp_path, execute=True, retry=retry)
    assert len(calls) == 3
    q.step(T, tmp_path, execute=True, retry=(102,))
    assert len(calls) == 4 and calls[3] == calls[2]
    labs.append(row("checks", 103))
    assert q.step(T, tmp_path) == (
        100,
        {"key": T.key, "build": 100, "runs": {"matrix": 101, "checks": 103}},
    )
    assert len(calls) == 4


@pytest.mark.parametrize(
    "fault",
    [
        {"run_attempt": 2},
        {"actor": {"id": 1}},
        {"head_sha": "e" * 40},
        {"head_branch": "other"},
        {"head_repository": {"id": 1}},
        {"event": "push"},
        {"path": ".github/workflows/production-publish.yml"},
    ],
)
def test_untrusted_run_never_dispatched(service, tmp_path, fault):
    builds, _, calls = service
    builds.append(row(**fault))
    with pytest.raises(q.Hold):
        q.step(T, tmp_path, execute=True)
    assert not calls


def test_binding_and_discovery_holds(service, tmp_path, monkeypatch):
    builds, _, calls = service
    with pytest.raises(q.Hold):
        q.step(T, tmp_path, execute=True, verified=100)
    builds.extend([row(), row(ident=101)])
    with pytest.raises(q.Hold):
        q.step(T, tmp_path, execute=True)
    builds[:] = [row()] * 100
    with pytest.raises(q.Hold):
        q.step(T, tmp_path, execute=True)
    builds[:] = [row()]
    monkeypatch.setattr(q, "inspect_run", lambda *a: ({"source": "9" * 40}, []))
    with pytest.raises(q.Hold):
        q.step(T, tmp_path, execute=True)
    with pytest.raises(q.Hold):
        q.step(replace(T, ledger="9" * 40), tmp_path, execute=True)
    assert not calls


@pytest.mark.parametrize("app", ["honcho-aio", "fastcrw-aio"])
def test_no_gbrain_labs_on_other_apps(service, tmp_path, app):
    target = replace(T, app=app)
    builds, _, calls = service
    builds.append(row(target=target))
    _, report = q.step(target, tmp_path, execute=True)
    assert report["kind"] == "native-review-only" and not calls
    with pytest.raises(q.Hold):
        q.dispatch(target, "matrix", 100)


def test_only_two_nonpublishing_workflows():
    for scope in ["build", "matrix", "checks"]:
        path, title, inputs = T.job(scope, None if scope == "build" else 100)
        doc = yaml.safe_load(Path(path).read_text())
        display = doc["run-name"]
        for key, value in inputs.items():
            display = display.replace("${{ inputs." + key + " }}", value)
        assert display == title
        assert set(doc[True]) == {"workflow_dispatch"}
        assert set(doc["permissions"].values()) == {"read"}
        assert not any("environment" in job for job in doc["jobs"].values())
    with pytest.raises(q.Hold):
        T.job("promote", 100)


def test_two_failed_scopes_require_both_ids(service, tmp_path):
    builds, labs, calls = service
    builds.append(row())
    labs.extend(
        [
            row("matrix", 101, conclusion="failure"),
            row("checks", 102, conclusion="timed_out"),
        ]
    )
    with pytest.raises(q.Hold):
        q.step(T, tmp_path, execute=True, retry=(101,))
    assert not calls
    q.step(T, tmp_path, execute=True, retry=(101, 102))
    assert [v["scope"] for _, v in calls] == ["matrix", "checks"]


def test_live_collector_interface(tmp_path):
    import inspect

    inspect.signature(q.lab.review).bind(
        T.key, 100, {"matrix": 101, "checks": 102}, archives=tmp_path
    )


def test_pagination_missing_or_drifting_pages(service, monkeypatch):
    rows = [{"id": n} for n in range(101, 0, -1)]

    def fetch(token, method, path):
        return {
            "total_count": 101,
            "workflow_runs": rows[:100] if path.endswith("page=1") else rows[100:],
        }

    monkeypatch.setattr(q.release_api, "request", fetch)
    assert q.history(q.lab.WORKFLOW) == rows
    rows.pop()
    with pytest.raises(q.Hold):
        q.history(q.lab.WORKFLOW)


def test_report_survives_interrupt_without_replacing_earlier_bytes(
    tmp_path, monkeypatch
):
    report = tmp_path / "review"
    with monkeypatch.context() as patch:

        def interrupt(*args):
            raise InterruptedError

        patch.setattr(q.os, "link", interrupt)
        with pytest.raises(InterruptedError):
            q.save_report(report, b"ok")
        assert not report.exists()
    q.save_report(report, b"ok")
    q.save_report(report, b"ok")
    with pytest.raises(q.Hold):
        q.save_report(report, b"replacement")
    alias = tmp_path / "symlink"
    alias.symlink_to(report)
    with pytest.raises(q.Hold):
        q.save_report(alias, b"ok")
    assert report.read_bytes() == b"ok"
