"""Check the original native artifact before concurrent fixture requests."""

import hashlib
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path

from aio_fleet.archive_audit import BUILD, checked_zip
from aio_fleet.baselines import docker
from aio_fleet.candidate_rehearsal import LOCAL, inspect_candidate
from aio_fleet.promotion import Hold

RUNS = {"current": "49845270405", "previous": "49838641417"}
ROOT = Path(__file__).resolve().parent


def require(condition):
    if not condition:
        raise Hold("Unexpected original archive, runner or observation")


def subject(item, kind, app, arch, scratch):
    facts = item["facts"]
    require(facts["app"] == app and facts["platform"] == "linux/" + arch)
    require(
        facts["fleet_run"] == RUNS[kind]
        and facts["attempt"] == "1"
        and str(item["id"]) == os.environ[kind.upper() + "_ID"]
    )
    path = scratch / (kind + ".zip")
    archive = scratch / (kind + ".tar")
    with checked_zip(path, item["digest"], BUILD) as z:
        require(z.read("index").decode().strip() == facts["index"])
        require(z.read("checksum").decode().strip() == facts["archive_sha256"])
        with z.open("image.tar") as src, archive.open("xb") as out:
            shutil.copyfileobj(src, out)
    with archive.open("rb") as stream:
        require(
            hashlib.file_digest(stream, "sha256").hexdigest() == facts["archive_sha256"]
        )
    subprocess.run(
        [
            "/usr/bin/skopeo",
            "copy",
            "--all",
            "--preserve-digests",
            "--dest-tls-verify=false",
            "oci-archive:" + str(archive),
            "docker://" + LOCAL + ":" + kind,
        ],
        check=True,
        timeout=900,
    )
    result = inspect_candidate(
        app,
        facts["revision"],
        arch,
        facts["index"],
        RUNS[kind],
        expected=facts["revision"],
    )
    ignored = {"attempt", "fleet_revision", "archive_sha256"}
    require(result == {k: v for k, v in facts.items() if k not in ignored})
    ref = LOCAL + "@" + facts["subject"]
    docker("pull", ref, timeout=900)
    config = docker("image", "inspect", "-f", "{{.Id}}", ref)
    require(config == facts["config"])
    print(
        "Bound artifact",
        kind,
        item["id"],
        RUNS[kind],
        facts["subject"],
        config,
        flush=True,
    )
    return config


def main():
    require(
        os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.environ.get("GITHUB_REPOSITORY") == "wgross19/aio-fleet"
        and os.environ.get("GITHUB_REF")
        == "refs/heads/test/closed-window-load-20261216"
        and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
        and os.environ.get("GITHUB_ACTOR") == "wgross19"
        and not any(
            os.getenv(k)
            for k in ("GH_TOKEN", "GITHUB_TOKEN", "DOCKER_HOST", "DOCKER_CONTEXT")
        )
    )
    app = os.environ["APP"]
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    require(arch == os.environ["ARCH"])
    scratch = Path(os.environ["RUNNER_TEMP"])
    data = json.loads((ROOT / "window_inputs.json").read_bytes())[app][arch]
    current = subject(data["current"], "current", app, arch, scratch)
    from window_load import exercise

    exercise(app, arch, current)
    require(
        docker(
            "image",
            "inspect",
            "-f",
            "{{.Id}}",
            LOCAL + "@" + data["current"]["facts"]["subject"],
        )
        == current
    )
    print("Verified concurrent trial", app, arch, current, flush=True)


if __name__ == "__main__":
    main()
