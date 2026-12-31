"""Only the original, pinned, disposable .896 rehearsal archive."""

import os
from pathlib import Path
from aio_fleet import hosted_receipts as host
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.dind_lab import check

root = Path(os.environ["RUNNER_TEMP"])
run = 53013723322
head = "2f51ee3738bbb848170d798fe3a13afa384b70fb"
path = f"runs/{run}"
meta = host.read(path)
check(
    meta["id"] == run
    and meta["run_attempt"] == 1
    and meta["event"] == "push"
    and meta["path"] == ".github/workflows/shadow-build.yml"
    and meta["status"] == "completed"
    and meta["conclusion"] == "success"
    and meta["head_branch"] == "rehearsal/final-896-build"
    and meta["head_sha"] == head == os.environ["BUILD_SHA"]
    and str(run) == os.environ["BUILD_RUN"]
    and meta["repository"]["id"] == meta["head_repository"]["id"] == host.FLEET_ID
    and meta["actor"]["id"] == meta["triggering_actor"]["id"] == host.OWNER,
    "shadow run",
)
(job,) = host.read(path + "/jobs")["jobs"]
check(
    job["name"] == "Build shadow"
    and job["id"] == 164149611517
    and job["conclusion"] == "success"
    and job["head_sha"] == head
    and all(step["conclusion"] == "success" for step in job["steps"]),
    "shadow job",
)
(artifact,) = host.read(path + "/artifacts")["artifacts"]
row = dict(
    id=int(os.environ["ZIP_ID"]),
    digest=os.environ["ZIP_SHA"],
    size=int(os.environ["ZIP_SIZE"]),
)
check(
    artifact["name"] == f"shadow-{run}-amd64"
    and not artifact["expired"]
    and (artifact["id"], artifact["digest"], artifact["size_in_bytes"])
    == (row["id"], row["digest"], row["size"]),
    "shadow artifact",
)
file = host.download(EvidenceStore(root / "shadow-evidence"), row)
os.link(file, os.environ["IMAGE_ZIP"])
