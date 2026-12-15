import json
from pathlib import Path

import pytest
import yaml

from aio_fleet import publish_waits as waits

TARGET = {
    "repo": "sample-aio",
    "publish": True,
    "sha": "a" * 40,
    "source": "main",
    "event": "push",
    "publish_components": ["aio"],
}
RUN = {
    "id": 42,
    "head_sha": "b" * 40,
    "head_branch": "main",
    "status": "waiting",
    "event": "schedule",
    "path": ".github/workflows/control-plane.yml",
}


def replay(target=TARGET, run=RUN, status="waiting", conclusion=None):
    def read(url):
        if "/jobs?" in url:
            return {
                "jobs": [
                    {
                        "status": status,
                        "name": waits._job(TARGET),
                        "conclusion": conclusion,
                    }
                ]
            }
        return {"workflow_runs": [run] if "status=" + run["status"] in url else []}

    return waits.coalesce([target], RUN["head_sha"], 99, read)


@pytest.mark.parametrize("state", ["waiting", "pending"])
def test_waiting_duplicate_is_deferred(state):
    assert replay(run=dict(RUN, status=state), status=state) == []


@pytest.mark.parametrize(
    "change",
    [
        {"sha": "c" * 40},
        {"repo": "other-aio"},
        {"publish_components": ["agent"]},
        {"publish": False},
        {"event": "pull_request"},
        {"source": "pr:1"},
    ],
)
def test_other_target_still_runs(change):
    t = dict(TARGET, **change)
    assert replay(t) == [t]


@pytest.mark.parametrize(
    "change",
    [
        {"id": 99},
        {"head_sha": "c" * 40},
        {"head_branch": "dev"},
        {"path": "other.yml"},
        {"event": "workflow_dispatch"},
    ],
)
def test_different_run_cannot_defer(change):
    assert replay(run=dict(RUN, **change)) == [TARGET]


def test_finished_job_does_not_defer():
    assert replay(status="completed", conclusion="cancelled") == [TARGET]


def test_unavailable_queue_keeps_original(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("GITHUB_SHA", RUN["head_sha"])
    monkeypatch.setenv("GITHUB_RUN_ID", "99")
    path = tmp_path / "poll-targets.json"
    before = json.dumps({"targets": [TARGET]})
    path.write_text(before)

    def fail(*args):
        raise OSError("unavailable")

    monkeypatch.setattr(waits, "coalesce", fail)
    waits.main()
    assert path.read_text() == before


def test_polls_filter_before_both_matrices():
    workflow = Path(__file__).parents[1] / ".github/workflows/control-plane.yml"
    control = yaml.safe_load(workflow.read_text())["jobs"]["control-plane"]
    assert control["permissions"]["actions"] == "read"
    script = next(
        s["run"] for s in control["steps"] if s["name"] == "Poll active repos"
    )
    assert script.index("tee poll-targets.json") < script.index(
        "aio_fleet.publish_waits"
    )
    assert script.index("aio_fleet.publish_waits") < script.index(
        "workflow poll-outputs"
    )


def test_mixed_matrix_retains_pr_and_different_sha():
    pr = {**TARGET, "publish": False, "source": "pr:9", "event": "pull_request"}
    changed = {**TARGET, "sha": "f" * 40}

    def read(url):
        if "/jobs?" in url:
            return {
                "jobs": [
                    {
                        "status": "waiting",
                        "name": waits._job(TARGET),
                        "conclusion": None,
                    }
                ]
            }
        if url.endswith("&page=1"):
            return {"workflow_runs": [{**RUN, "head_branch": "another"}] * 100}
        return {"workflow_runs": [RUN]}

    assert waits.coalesce([TARGET, pr, changed], RUN["head_sha"], 99, read) == [
        pr,
        changed,
    ]


@pytest.mark.parametrize("event", ["workflow_dispatch", "push", "pull_request"])
def test_other_events_do_not_consult_queue(monkeypatch, event):
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setattr(waits, "coalesce", lambda *_: pytest.fail("attempted lookup"))
    waits.main()
