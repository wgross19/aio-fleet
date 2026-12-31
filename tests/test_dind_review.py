"""Verify the job, archive, and measured lifecycle independently."""

import zipfile
from datetime import UTC, datetime

import pytest

from aio_fleet import dind_review as review
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest


@pytest.mark.parametrize(
    "fault",
    [
        "",
        "commit",
        "job",
        "attempt",
        "expired",
        "step",
        "digest",
        "build",
        "monitor",
        "extra",
    ],
)
def test_verified_archive(tmp_path, fault):
    now = datetime.fromtimestamp(200, UTC)
    commit = "a" * 40
    build = {
        "identity": {
            "completed": datetime.fromtimestamp(90, UTC).isoformat(),
            "id": 23,
            "fleet": "b" * 40,
        }
    }
    pin = {"run": 24, "commit": commit, "workflow": ".github/workflows/lab.yml"}
    ident = {
        "run": 24,
        "attempt": 1,
        "controller": "b" * 40,
        "build": review.dm.pin(build),
    }
    path = tmp_path / "matrix.zip"
    with zipfile.ZipFile(path, "w") as z:
        if fault == "build":
            ident["build"] = "sha256:" + "0" * 64
        z.writestr("matrix.json", review._canonical(ident))
        z.writestr("observations.json", "{}")
        z.writestr(
            "telemetry",
            "".join(
                f"{t} 4000000 2000000 1024\n"
                for t in range(100, 180, 6 if fault == "monitor" else 1)
            ),
        )
        if fault == "extra":
            z.writestr("untrusted", "data")
    repo = {"id": review.hosted.FLEET_ID}
    actor = {"id": review.hosted.OWNER}
    run = {
        "id": 24,
        "event": "push",
        "path": pin["workflow"],
        "actor": actor,
        "triggering_actor": actor,
        "repository": repo,
        "head_repository": repo,
        "head_sha": commit,
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "success",
    }
    job = {
        "run_id": 24,
        "run_attempt": 1,
        "head_sha": commit,
        "started_at": build["identity"]["completed"],
        "completed_at": now.isoformat(),
        "name": "matrix",
        "runner_group_name": "GitHub Actions",
        "labels": ["ubuntu-24.04"],
        "status": "completed",
        "conclusion": "success",
        "steps": [
            {"status": "completed", "conclusion": "success", "name": s}
            for s in [
                "Fetch immutable public inputs",
                "Read original first-attempt candidate",
                "Isolated lifecycle and cleanup",
                "Retain only sanitized matrix measurements",
            ]
        ],
    }
    art = {
        "expired": False,
        "size_in_bytes": path.stat().st_size,
        "digest": digest(path.read_bytes()),
        "workflow_run": {
            "id": 24,
            "head_sha": commit,
            "repository_id": repo["id"],
            "head_repository_id": repo["id"],
        },
    }
    if fault == "commit":
        pin["commit"] = "c" * 40
    if fault == "job":
        job["conclusion"] = "failure"
    if fault == "attempt":
        run["run_attempt"] = 2
    if fault == "expired":
        art["expired"] = True
    if fault == "step":
        job["steps"][2]["conclusion"] = "skipped"
    if fault == "digest":
        art["digest"] = "sha256:" + "0" * 64
    responses = {
        "runs/24": run,
        "runs/24/attempts/1/jobs?per_page=100": {"total_count": 1, "jobs": [job]},
        "runs/24/artifacts?per_page=100": {"total_count": 1, "artifacts": [art]},
    }

    def observe():
        return review.observe("matrix", pin, path, build, now, responses.__getitem__)

    if fault:
        with pytest.raises(Hold):
            observe()
    else:
        assert observe()["observations.json"] == b"{}"
