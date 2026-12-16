import json
import urllib.request
import zipfile
from copy import deepcopy

import pytest
from test_archive_audit import make_pair
from test_public_release import complete
from test_release_build import metrics

from aio_fleet import hosted_receipts as h
from aio_fleet.candidate_rehearsal import FIXTURES
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.promotion import Hold

SHA = "f" * 40
APP = "fastcrw-aio"


def actions(app=APP):
    jobs, artifacts = h.requirements(42, {app: h.platform_names(complete(app)[0])})
    actor = {"login": "wgross19", "id": h.OWNER}
    repo = {"id": h.FLEET_ID, "full_name": h.REPOSITORY}
    meta = {
        "id": 42,
        "event": "workflow_dispatch",
        "head_sha": SHA,
        "head_branch": "main",
        "status": "completed",
        "conclusion": "success",
        "workflow_id": 1,
        "run_attempt": 1,
        "path": h.WORKFLOW,
        "actor": actor,
        "triggering_actor": actor.copy(),
        "repository": repo,
        "head_repository": repo.copy(),
        "updated_at": "2026-12-16T01:00:00Z",
    }
    result = {
        "runs/42": meta,
        "workflows/qualified-build.yml": {
            "id": 1,
            "path": h.WORKFLOW,
            "state": "active",
        },
    }
    steps = []
    for i, (name, (label, required)) in enumerate(jobs.items()):
        steps.append(
            {
                "id": i + 1,
                "run_id": 42,
                "name": name,
                "labels": [label],
                "run_attempt": 1,
                "head_sha": SHA,
                "runner_group_name": "GitHub Actions",
                "status": "completed",
                "conclusion": "success",
                "steps": [
                    {"status": "completed", "conclusion": "success", "name": s}
                    for s in ("Set up job", *required, "Complete job")
                ],
            }
        )
    result["runs/42/attempts/1/jobs?per_page=100"] = {
        "total_count": len(steps),
        "jobs": steps,
    }
    objects = []
    for i, name in enumerate(artifacts):
        objects.append(
            {
                "id": 300 + i,
                "name": name,
                "expired": False,
                "size_in_bytes": 1024,
                "digest": "sha256:" + "0" * 64,
                "workflow_run": {
                    "head_sha": SHA,
                    "head_branch": "main",
                    "repository_id": h.FLEET_ID,
                    "head_repository_id": h.FLEET_ID,
                    "id": 42,
                },
            }
        )
    result["runs/42/artifacts?per_page=100"] = {
        "total_count": len(objects),
        "artifacts": objects,
    }
    return jobs, artifacts, result


@pytest.mark.parametrize("app", FIXTURES)
def test_exact_job_set(app):
    jobs, artifacts, result = actions(app)
    obs = h.observe(42, h.WORKFLOW, SHA, jobs, artifacts, result.__getitem__)
    assert set(obs["artifacts"]) == set(artifacts)
    assert set(obs["jobs"]) == set(jobs)


@pytest.mark.parametrize(
    "fault",
    [
        "event",
        "rerun",
        "fork",
        "actor",
        "triggering",
        "branch",
        "path",
        "workflow",
        "job",
        "group",
        "step",
        "skipped",
        "duplicate",
        "missing",
        "sequence",
        "count",
        "label",
        "name",
        "expired",
        "archive",
        "tampered",
        "run",
        "size",
        "swap",
        "move",
    ],
)
def test_fail_on_partial_job_or_changed_issuer(fault):
    jobs, artifacts, result = actions()
    run = result["runs/42"]
    rows = result["runs/42/attempts/1/jobs?per_page=100"]["jobs"]
    files = result["runs/42/artifacts?per_page=100"]["artifacts"]
    if fault == "event":
        run["event"] = "pull_request"
    elif fault == "rerun":
        run["run_attempt"] = 2
    elif fault == "fork":
        run["head_repository"]["id"] = 33
    elif fault == "actor":
        run["actor"]["id"] = 1
    elif fault == "triggering":
        run["triggering_actor"]["id"] = 1
    elif fault == "branch":
        run["head_branch"] = "feature"
    elif fault == "path":
        run["path"] = "other.yml"
    elif fault == "workflow":
        run["workflow_id"] = 7
    elif fault == "job":
        rows[0]["status"] = "pending"
    elif fault == "group":
        rows[-1]["runner_group_name"] = "self-hosted"
    elif fault == "step":
        rows[-1]["steps"][2]["name"] = "replaced"
    elif fault == "skipped":
        rows[-1]["steps"][1]["conclusion"] = "skipped"
    elif fault == "duplicate":
        rows[1]["id"] = rows[0]["id"]
    elif fault == "missing":
        rows.pop()
    elif fault == "sequence":
        rows[-1]["steps"].reverse()
    elif fault == "count":
        result["runs/42/artifacts?per_page=100"]["total_count"] = 200
    elif fault == "label":
        rows[-1]["labels"] = ["ubuntu-24.04-arm"]
    elif fault == "name":
        files[1]["name"] = files[0]["name"]
    elif fault == "expired":
        files[0]["expired"] = True
    elif fault == "archive":
        files[0]["workflow_run"]["head_repository_id"] = 99
    elif fault == "tampered":
        files[0]["digest"] = "unknown"
    elif fault == "run":
        files[0]["workflow_run"]["id"] = 99
    elif fault == "size":
        files[1]["size_in_bytes"] = h.MAX_TAR
    elif fault == "swap":
        files[1]["id"] = files[0]["id"]

    def read(path):
        value = deepcopy(result[path])
        if fault == "move":
            run["updated_at"] = "2026-12-16T01:30:00Z"
        return value

    with pytest.raises(Hold):
        h.observe(42, h.WORKFLOW, SHA, jobs, artifacts, read)


def test_redirect_drops_all_authorization():
    req = urllib.request.Request(
        h.API + "artifacts/123/zip", headers={"Authorization": "bearer sensitive"}
    )
    redirect = h._Redirect()

    def resolve(url):
        return redirect.redirect_request(req, None, 302, "", {}, url)

    assert not resolve("https://store.blob.core.windows.net/item").has_header(
        "Authorization"
    )
    for url in (
        "http://store.blob.core.windows.net/item",
        "https://arbitrary.example.com/url",
        "https://bad.blob.core.windows.net.example.com/token",
        "https://name@store.blob.core.windows.net/url",
    ):
        with pytest.raises(Hold):
            resolve(url)


@pytest.mark.parametrize(
    "fault", [None, "labels", "reservation", "source", "runtime", "zip", "attempt"]
)
def test_reconstruct_actual_zips(tmp_path, fault):
    repo, _ = complete(APP)
    source = FIXTURES[APP][0]
    pair = make_pair(
        tmp_path,
        None,
        APP,
        "amd64",
        labels={
            "org.opencontainers.image.revision": source,
            "org.opencontainers.image.version": "stale"
            if fault == "labels"
            else "trial",
        },
    )
    with zipfile.ZipFile(pair["observation"]) as obs:
        facts = json.loads(obs.read("candidate.json"))
    workloads = metrics(APP, facts["config"])
    if fault == "runtime":
        workloads[0]["image"] = "sha256:" + "0" * 64
    report = {
        "reservation": "other" if fault == "reservation" else "trial",
        "version": "trial",
        "facts": facts,
        "workload": workloads,
    }
    with zipfile.ZipFile(pair["observation"], "w") as out:
        out.writestr("native.json", json.dumps(report))
    jobs, artifacts, result = actions()
    observed = h.observe(42, h.WORKFLOW, SHA, jobs, artifacts, result.__getitem__)
    store = EvidenceStore(tmp_path / "store")
    for name, row in observed["artifacts"].items():
        path = pair["build" if name.startswith("candidate-") else "observation"]
        row.update(digest=h.digest(path.read_bytes()), size=path.stat().st_size)
        with path.open("rb") as f:
            store.ingest(f, row["digest"], row["size"])
        if fault == "zip":
            row["size"] += 1
    if fault == "attempt":
        observed["attempt"] = 2
    info = {
        "source": "b" * 40 if fault == "source" else source,
        "reservation": "trial",
        "version": "trial",
    }
    if fault:
        with pytest.raises(Hold):
            h.collect(store, repo, info, 42, observed)
    else:
        build, objects = h.collect(store, repo, info, 42, observed)
        assert [build["index"], build["size"]] in objects and len(
            build["artifacts"]
        ) == 2
        assert build["platforms"]["linux/amd64"] == facts["subject"]
        assert build["measurements"]["linux/amd64"] == workloads
