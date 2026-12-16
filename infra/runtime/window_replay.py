"""Run the app-owned test suites against an exact diagnostic image on disposable runners."""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from aio_fleet.archive_audit import BUILD, checked_zip
from aio_fleet.baselines import docker
from aio_fleet.candidate_rehearsal import LOCAL, inspect_candidate
from aio_fleet.promotion import Hold

RUNS = {"current": "49845270405"}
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
        == "refs/heads/test/closed-window-integration-20261216"
        and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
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
    record = data["current"]["facts"]
    revision = os.environ["APP_REVISION"]
    require(revision == record["revision"])
    path = Path("reviewed").resolve()

    def checkout():
        require(
            subprocess.check_output(
                ["git", "-C", path, "rev-parse", "HEAD"], text=True
            ).strip()
            == revision
        )
        subprocess.run(
            ["git", "-C", path, "diff", "--exit-code", "--quiet", "HEAD"], check=True
        )

    checkout()
    tag = app + ":pytest"
    docker("tag", current, tag)
    candidate = LOCAL + "@" + record["subject"]

    def check_image():
        for name in (tag, candidate):
            require(docker("image", "inspect", "-f", "{{.Id}}", name) == current)

    check_image()
    print("Testing pinned application", app, arch, revision, current, flush=True)
    if arch == "amd64":
        timeout = 600 if app == "fastcrw-aio" else 90
        env = dict(
            os.environ, AIO_PYTEST_USE_PREBUILT_IMAGE="true", AIO_PYTEST_IMAGE=tag
        )
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "aio_fleet.strict_pytest",
                "--aio-strict-require-docker",
                "--aio-strict-timeout-seconds",
                "3100",
                "--",
                "-ra",
                "tests/integration",
                "-m",
                "integration",
                "--timeout=" + str(timeout),
            ],
            cwd=path,
            env=env,
            check=True,
            timeout=3200,
        )
    else:
        require(arch == "arm64" and app in ("honcho-aio", "gbrain-aio"))
        previous = {
            "gbrain-aio": "dub19/gbrain-aio@sha256:11e652320b22305037588a1f0f2afbf2dce72c231e399e89bdee4450271a381a",
            "honcho-aio": "dub19/honcho-aio@sha256:7a532cdc01e2d34cb52589fb64e3c784f8d8c979d027e81e4f1528c48a64511b",
        }[app]
        docker("pull", "--platform=linux/arm64", previous, timeout=900)
        previous_id = docker("image", "inspect", "-f", "{{.Id}}", previous)
        require(
            previous_id != current
            and docker("image", "inspect", "-f", "{{.Architecture}}", previous)
            == "arm64"
        )
        print("Pinned previous", app, arch, previous, previous_id, flush=True)
        out = scratch / "app-receipts"
        junit = scratch / "release.xml"
        require(not out.exists() and not junit.exists())
        env = dict(
            os.environ,
            AIO_PREVIOUS_IMAGE=previous,
            AIO_CANDIDATE_IMAGE=candidate,
            AIO_RELEASE_ARCH=arch,
            AIO_RELEASE_RECEIPTS_DIR=str(out),
        )
        if app == "honcho-aio":
            env.update(AIO_RELEASE_NATIVE_DOCKER="1", AIO_SUITE_GIT_HEAD=revision)
            module = "aio_fleet.honcho_native_check"
            expected = [
                "--expected-mode",
                "host-default",
                "--expected-arch",
                arch,
                "--expected-suite-sha",
                revision,
            ]
        else:
            module = "aio_fleet.native_release"
            expected = ["--expected-sha", revision]
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "tests/release",
                "--junitxml",
                junit,
            ],
            cwd=path,
            env=env,
            check=True,
            timeout=2900,
        )
        require(docker("image", "inspect", "-f", "{{.Id}}", previous) == previous_id)
        subprocess.run(
            [sys.executable, "-I", "-m", module, "junit", junit, "--pytest-rc", "0"],
            check=True,
        )
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                module,
                "receipts",
                out,
                *expected,
                "--expected-previous",
                previous,
                "--expected-previous-id",
                previous_id,
                "--expected-candidate",
                candidate,
                "--expected-candidate-id",
                current,
                "--summary",
                scratch / "verified-summary.md",
            ],
            check=True,
        )
    checkout()
    check_image()
    print("Verified app-owned suite", app, arch, revision, current, flush=True)


if __name__ == "__main__":
    main()
