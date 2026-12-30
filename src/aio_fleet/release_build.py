"""Select the reviewed release in the remote ledger, never a caller's SHA.

Only the builder and the disposable native test worker use this entry point.
Neither role can write Git, cloud storage, environments or registry tags.
"""

import json
import math
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from aio_fleet import candidate_rehearsal as native
from aio_fleet.baselines import docker
from aio_fleet.journal import transaction
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST, SHA, VERSION, decide
from aio_fleet.publisher_policy import APPS
from aio_fleet.release_chain import tip
from aio_fleet.release_ledger import Ledger
from aio_fleet.release_owner import REPOSITORY
from aio_fleet.sealed_transfer import _unique

WORKFLOW = ".github/workflows/qualified-build.yml"
TRIAL = {
    **{app: r[0] for app, r in native.FIXTURES.items()},
    "fastcrw-aio": "cff4f8d6bda8dcf78e609f50ec6f09feb91d8011",
}
TRIAL_APPS = {"trial": APPS, **{f"trial-{app}": (app,) for app in APPS}}
RAM = {"fastcrw-aio": 512, "gbrain-aio": 1536, "honcho-aio": 1280}
COUNTERS = {
    "data_before",
    "data_after",
    "peak_bytes",
    "cpu_usec",
    "image_bytes",
    "ready_including_probes_ms",
}
REQUIRED = {
    "fastcrw-aio": {"storage", "api", "renderer"},
    "gbrain-aio": {
        "storage",
        "brain",
        "lan-address",
        "api",
        "https-listener",
        "postgres",
    },
    "honcho-aio": {"storage", "models", "local-provider", "api", "postgres", "redis"},
}


STORAGE = {
    "staging": "github-actions",
    "retention_days": 7,
    "backup": "seaweedfs",
    "releases_per_app": 3,
}


def check_storage(doc):
    if (
        transaction(doc.get("storage")) != transaction(STORAGE)
        or {"archive", "attestor"} & doc.keys()
    ):
        raise Hold(
            "Expected Actions staging and three completed releases per app on SeaweedFS"
        )


def policy():
    doc = json.loads(Path("production.json").read_bytes(), object_pairs_hook=_unique)
    if (
        set(doc) != {"schema", "channels", "storage", "controller"}
        or doc["schema"] != 1
        or set(doc["channels"]) != set(APPS)
        or any(
            row["route"] not in ("legacy", "hold", "sealed")
            for row in doc["channels"].values()
        )
    ):
        raise Hold("Unknown production policy")
    check_storage(doc)
    return doc


def stable(repo, key, ledger):
    """Return one unconsumed, verified source binding."""
    data = ledger.data
    if (
        not re.fullmatch("[a-f0-9]{64}", key)
        or not data
        or data.get("writer")
        or not data.get("active")
        or ledger.repo != repo
        or ledger.head != ledger._remote()
    ):
        raise Hold("No available release reservation")
    active = data["active"]
    claim = active["claim"]
    records = active["records"]
    if (
        active["id"] != key
        or transaction(claim) != key
        or active["image"] is not None
        or active["verified"]
        or set(records) != {"source"}
    ):
        raise Hold("Release already built or changed")
    state = records["source"]["state"]
    if (
        decide(repo, state).action != "build_candidate"
        or state["version"] != claim["version"]
        or state["upstream_sha"] != claim["upstream_sha"]
        or state["main_sha"] != tip(repo.github_repo)
        or ledger.head != ledger._remote()
    ):
        raise Hold("Unapproved release source")
    if repo.name == "gbrain-aio":
        from aio_fleet import dind_policy

        dind_policy.preflight(
            repo, records["source"], key, ledger.head, datetime.now(UTC)
        )
    return state


def plan(app, key):
    if app in TRIAL_APPS:
        if key != "":
            raise Hold("A trial cannot take a release reservation")
        rows = [
            {**r, "sha": TRIAL[r["app"]], "key": "trial", "version": "trial"}
            for r in native.matrix()["include"]
            if r["app"] in TRIAL_APPS[app]
        ]
        if {r["app"] for r in rows} != set(TRIAL_APPS[app]):
            raise Hold("Missing trial channel")
        return {"include": rows}
    fleet_sha = os.environ.get("GITHUB_SHA", "")
    if (
        app not in APPS
        or not isinstance(key, str)
        or not re.fullmatch("[0-9a-f]{64}", key)
        or policy()["channels"][app]["route"] != "sealed"
        or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or os.environ.get("GITHUB_REPOSITORY") != REPOSITORY
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
        or os.environ.get("GITHUB_WORKFLOW_REF")
        != f"{REPOSITORY}/{WORKFLOW}@refs/heads/main"
        or not SHA.fullmatch(fleet_sha)
        or fleet_sha != tip(REPOSITORY)
    ):
        raise Hold("Production build not enabled for this channel")
    repo = load_manifest(Path("fleet.yml")).repo(app)
    state = stable(repo, key, Ledger(repo))
    rows = [
        {**r, "sha": state["main_sha"], "key": key, "version": state["version"]}
        for r in native.matrix()["include"]
        if r["app"] == app
    ]
    if ["linux/" + r["arch"] for r in rows] != repo.publish_platforms.split(","):
        raise Hold("Unsupported platform matrix")
    return {"include": rows}


def diagnostics(app, name, markers):
    first = docker("exec", name, "aio", "doctor", "--json")
    second = docker("exec", name, "aio", "diagnostics", "export")
    for raw in (first, second):
        if any(marker in raw for marker in markers):
            raise Hold("Diagnostics exposed a test secret")
        doc = json.loads(raw, object_pairs_hook=_unique)
        if (
            set(doc) != {"app", "schema", "runtime", "checks"}
            or doc["schema"] != 1
            or doc["app"] != app
            or not doc["checks"]
            or not REQUIRED[app].issubset(
                {c["name"] for c in doc["checks"] if c["status"] == "pass"}
            )
            or len({c["name"] for c in doc["checks"]}) != len(doc["checks"])
            or any(
                set(c) != {"name", "status", "advice"}
                or c["status"] not in {"pass", "notice"}
                for c in doc["checks"]
            )
        ):
            raise Hold("Invalid runtime health report")


def validate_resources(app, config, rows):
    phases = (
        ["install", "recreate"]
        if app == "fastcrw-aio"
        else ["install", "restore", "recreate"]
    )
    if (
        app not in APPS
        or not DIGEST.fullmatch(config)
        or not isinstance(rows, list)
        or [r["phase"] for r in rows] != phases
    ):
        raise Hold("Missing workload measurements")
    for row in rows:
        if (
            set(row)
            != COUNTERS
            | {
                "app",
                "phase",
                "image",
                "ram_mib",
                "cpus",
                "minimum_established",
                "workload_ms",
            }
            or row["image"] != config
            or row["app"] != app
            or type(row["cpus"]) is not int
            or row["cpus"] != 1
            or row["ram_mib"] != RAM[app]
            or row["minimum_established"] is not False
            or any(type(row[k]) is not int or row[k] <= 0 for k in COUNTERS)
            or row["peak_bytes"] > RAM[app] * 1024**2
            or row["image_bytes"] != rows[0]["image_bytes"]
            or len(row["workload_ms"]) != 6
            or any(
                type(v) not in (float, int) or not math.isfinite(v) or v <= 0
                for v in row["workload_ms"]
            )
        ):
            raise Hold("Resource measurements failed or unavailable")


def record(rows):
    facts = json.loads(Path("candidate.json").read_bytes(), object_pairs_hook=_unique)
    app = os.environ["APP"]
    release = os.environ["RESERVATION"]
    version = os.environ["VERSION"]
    if (
        os.environ["RUNNER_ENVIRONMENT"] != "github-hosted"
        or os.getenv("DOCKER_HOST")
        or os.getenv("DOCKER_CONTEXT")
        or app not in APPS
        or facts["app"] != app
        or facts["platform"] != "linux/" + os.environ["ARCH"]
        or not SHA.fullmatch(facts["revision"])
        or facts["revision"] != os.environ["APP_SHA"]
        or facts["config"]
        != docker("image", "inspect", "-f", "{{.Id}}", native.FIXTURES[app][1])
        or (
            release == "trial"
            and (TRIAL[app] != facts["revision"] or version != "trial")
        )
        or (
            release != "trial"
            and (
                not VERSION.fullmatch(version)
                or not re.fullmatch(r"[a-f0-9]{64}", release)
            )
        )
    ):
        raise Hold("Incorrect candidate context")
    validate_resources(app, facts["config"], rows)
    row = {"facts": facts, "reservation": release, "version": version, "workload": rows}
    Path("native.json").write_text(json.dumps(row, sort_keys=True) + "\n")
    print("Native workload", json.dumps(row["workload"]), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["plan"]:
        print(
            "matrix="
            + json.dumps(
                plan(os.environ["APP"], os.environ["RESERVATION"]),
                separators=(",", ":"),
            )
        )
    elif sys.argv[1:] == ["verify"]:
        native.rehearse(expected=os.environ["APP_SHA"])
    else:
        raise SystemExit("Use plan or verify")
