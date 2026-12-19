"""Native, read-only rehearsal of one immutable archive per platform."""

import hashlib
import http.client
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

from aio_fleet.baselines import docker
from aio_fleet.image_statements import LIMIT, statement_set
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST, SHA

# Existing history fixtures only. These are not approved releases.
FIXTURES = {
    "fastcrw-aio": ("831cdc482279f42e6bebb883c396e6967a43dc29", "rehearsal:local"),
    "gbrain-aio": ("ac938eb151a0f29e3e3a0cd5b8839bceb4697d84", "gbrain-replay:local"),
    "honcho-aio": ("d9cdc943979421567f317d0c284e985e2763e4d4", "honcho-replay:local"),
}
RUNNERS = {"amd64": "ubuntu-24.04", "arm64": "ubuntu-24.04-arm"}
LOCAL = "127.0.0.1:5111/factory/candidate"


def matrix():
    """Plan build, qualification and transfer from the same trusted Fleet checkout."""
    manifest = load_manifest()
    rows = []
    for app, (sha, _) in FIXTURES.items():
        for name in manifest.repo(app).publish_platforms.split(","):
            arch = name.removeprefix("linux/")
            rows.append({"app": app, "sha": sha, "arch": arch, "runner": RUNNERS[arch]})
    return {"include": rows}


def read(kind, digest):
    if kind not in ("blobs", "manifests") or not DIGEST.fullmatch(digest):
        raise Hold("Unexpected registry path")
    conn = http.client.HTTPConnection("127.0.0.1", 5111, timeout=60)
    try:
        conn.request(
            "GET",
            f"/v2/factory/candidate/{kind}/{digest}",
            headers={
                "Accept": "application/vnd.oci.image.index.v1+json,application/vnd.oci.image.manifest.v1+json,application/octet-stream"
            },
        )
        response = conn.getresponse()
        raw = response.read(LIMIT + 1)
        if (
            response.status != 200
            or len(raw) > LIMIT
            or "sha256:" + hashlib.sha256(raw).hexdigest() != digest
        ):
            raise Hold("Registry object differs from requested digest")
        return raw
    finally:
        conn.close()


def inspect_candidate(app, revision, arch, index, run, expected=None):
    if (
        app not in FIXTURES
        or revision != (FIXTURES[app][0] if expected is None else expected)
        or not SHA.fullmatch(revision)
        or arch not in RUNNERS
        or (app == "fastcrw-aio" and arch != "amd64")
    ):
        raise Hold("Unexpected rehearsal revision or platform")
    records = json.loads(read("manifests", index))["manifests"]
    images = [
        r
        for r in records
        if r["platform"]["os"] == "linux" and r["platform"]["architecture"] == arch
    ]
    if len(records) != 2 or len(images) != 1:
        raise Hold("Require one platform and its evidence")
    digest = images[0]["digest"]
    key = "linux/" + arch
    evidence = statement_set(app, revision, index, {key: digest}, read)[key]
    if evidence["fleet_run"] != run:
        raise Hold("Evidence from another run")
    manifest = json.loads(read("manifests", digest))
    config = manifest["config"]["digest"]
    info = json.loads(read("blobs", config))
    if info["architecture"] != arch or info["os"] != "linux":
        raise Hold("Unexpected runtime platform")
    return dict(app=app, platform=key, index=index, config=config, **evidence)


def rehearse(*, expected=None):
    if os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or os.getenv("DOCKER_HOST"):
        raise Hold("Disposable hosted runner required")
    app, arch = os.environ["APP"], os.environ["ARCH"]
    if {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine()) != arch:
        raise Hold("Require native runner")
    root = Path(os.environ["RUNNER_TEMP"]) / "candidate"
    archive = root / "image.tar"
    index = (root / "index").read_text().strip()
    with archive.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    if (root / "checksum").read_text().strip() != checksum or not DIGEST.fullmatch(
        index
    ):
        raise Hold("Archive changed during transfer")
    subprocess.run(
        [
            "/usr/bin/skopeo",
            "copy",
            "--all",
            "--preserve-digests",
            "--dest-tls-verify=false",
            "oci-archive:" + str(archive),
            "docker://" + LOCAL + ":trial",
        ],
        check=True,
        timeout=900,
    )
    result = inspect_candidate(
        app, os.environ["APP_SHA"], arch, index, os.environ["GITHUB_RUN_ID"], expected
    )
    ref = LOCAL + "@" + result["subject"]
    docker("pull", ref, timeout=900)
    config = docker("image", "inspect", "-f", "{{.Id}}", ref)
    if config != result["config"]:
        raise Hold("Pulled config does not match the verified platform")
    docker("tag", config, FIXTURES[app][1])
    result.update(
        archive_sha256=checksum,
        fleet_revision=os.environ["GITHUB_SHA"],
        attempt=os.environ["GITHUB_RUN_ATTEMPT"],
    )
    print("Verified candidate", json.dumps(result, sort_keys=True), flush=True)
    Path("candidate.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    if sys.argv[1:] == ["matrix"]:
        print("matrix=" + json.dumps(matrix(), separators=(",", ":")))
    elif sys.argv[1:] == ["verify"]:
        rehearse()
    else:
        raise SystemExit("Use matrix or verify")
