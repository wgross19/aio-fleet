"""Assemble qualified native images and replay an interrupted transfer on loopback."""

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from aio_fleet.archive_audit import BUILD, MAX_TAR, REPORT, check_graph
from aio_fleet.candidate_rehearsal import FIXTURES, matrix
from aio_fleet.image_statements import statement_set
from aio_fleet.promotion import Hold, Skopeo
from aio_fleet.public_release import DIGEST, SHA

INDEX = "application/vnd.oci.image.index.v1+json"
TARGETS = ("127.0.0.1:5111/factory/app", "127.0.0.1:5112/factory/app")


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def hash_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def bounded(directory, layout):
    if directory.is_symlink() or {p.name for p in directory.iterdir()} != set(layout):
        raise Hold("Unexpected artifact directory")
    for name, limit in layout.items():
        path = directory / name
        if (
            path.is_symlink()
            or not path.is_file()
            or not 0 < path.stat().st_size <= limit
        ):
            raise Hold("Invalid artifact member")


def assemble(root, layout, app, run, attempt, revision, *, source_sha=None, repo=None):
    if (
        app not in FIXTURES
        or not SHA.fullmatch(revision)
        or not all(re.fullmatch("[1-9][0-9]*", x) for x in (run, attempt))
    ):
        raise Hold("Invalid rehearsal identity")
    if repo is None:
        arches = [row["arch"] for row in matrix()["include"] if row["app"] == app]
    else:
        if repo.name != app:
            raise Hold("Platform policy belongs to another application")
        arches = [p.removeprefix("linux/") for p in repo.publish_platforms.split(",")]
    prefix = f"{run}-{attempt}-{app}-"
    expected = {
        kind + "-" + prefix + a for a in arches for kind in ("candidate", "observation")
    }
    if {p.name for p in root.iterdir()} != expected:
        raise Hold("Require exactly the expected platform pairs")
    blobs = layout / "blobs/sha256"
    blobs.mkdir(parents=True)
    images, evidence, reports = [], [], {}

    def read(kind, key):
        if not DIGEST.fullmatch(key):
            raise Hold("Malformed object identity")
        return (blobs / key[7:]).read_bytes()

    for arch in arches:
        source = root / ("candidate-" + prefix + arch)
        reported = root / ("observation-" + prefix + arch)
        bounded(source, BUILD)
        bounded(reported, REPORT)
        archive = source / "image.tar"
        sha = hash_file(archive)
        index = (source / "index").read_text().strip()
        if sha != (source / "checksum").read_text().strip() or not DIGEST.fullmatch(
            index
        ):
            raise Hold("Archive changed")
        with tarfile.open(archive, mode="r:") as tar:
            facts, _ = check_graph(tar, index, app, arch, run, expected=source_sha)
            facts.update(archive_sha256=sha, attempt=attempt, fleet_revision=revision)
            if facts != json.loads((reported / "candidate.json").read_bytes()):
                raise Hold("Different qualification receipt")
            reports[facts["platform"]] = facts
            # check_graph validated every member. Copy only hashed objects,
            # never archive pathnames, permissions or links.
            for member in tar.getmembers():
                if not member.isfile() or not member.name.startswith("blobs/sha256/"):
                    continue
                key = member.name.split("/")[-1]
                if key == index[7:] or (blobs / key).exists():
                    continue
                with tar.extractfile(member) as src, (blobs / key).open("xb") as dest:
                    shutil.copyfileobj(src, dest, 1024**2)
            native = json.loads(tar.extractfile("blobs/sha256/" + index[7:]).read())
            for desc in native["manifests"]:
                # BuildKit may inline a small config without a separate tar
                # member. Preserve those bytes as well. Recovery materializes
                # the same complete graph and requires an exact inventory.
                manifest = json.loads(read("manifests", desc["digest"]))
                for item in (manifest["config"], *manifest["layers"]):
                    if "data" in item:
                        payload = base64.b64decode(item["data"], validate=True)
                        if (
                            digest(payload) != item["digest"]
                            or len(payload) != item["size"]
                        ):
                            raise Hold("Changed inline content")
                        target = blobs / item["digest"][7:]
                        if not target.exists():
                            with target.open("xb") as out:
                                out.write(payload)
                if desc["digest"] == facts["subject"]:
                    images.append(desc)
                else:
                    evidence.append(desc)

    raw = encode(
        {"schemaVersion": 2, "mediaType": INDEX, "manifests": images + evidence}
    )
    key = digest(raw)
    (blobs / key[7:]).write_bytes(raw)
    platforms = {name: r["subject"] for name, r in reports.items()}
    combined = statement_set(
        app,
        FIXTURES[app][0] if source_sha is None else source_sha,
        key,
        platforms,
        read,
    )
    for name, row in combined.items():
        if any(reports[name][k] != v for k, v in row.items()):
            raise Hold("Combined evidence differs from qualification")
    descriptor = {
        "mediaType": INDEX,
        "digest": key,
        "size": len(raw),
        "annotations": {"org.opencontainers.image.ref.name": "trial"},
    }
    (layout / "index.json").write_bytes(
        encode({"schemaVersion": 2, "manifests": [descriptor]})
    )
    (layout / "oci-layout").write_bytes(encode({"imageLayoutVersion": "1.0.0"}))
    return raw, reports


def copy(source, destination, option):
    subprocess.run(
        [
            "/usr/bin/skopeo",
            "copy",
            "--all",
            "--preserve-digests",
            option,
            source,
            destination,
        ],
        check=True,
        timeout=900,
    )


def compare_blobs(layout, returned):
    count = 0
    for blob in (layout / "blobs/sha256").iterdir():
        other = returned / "blobs/sha256" / blob.name
        if (
            not other.is_file()
            or other.is_symlink()
            or other.stat().st_size > MAX_TAR
            or other.stat().st_size != blob.stat().st_size
            or hash_file(other) != blob.name
        ):
            raise Hold("Round-trip object mismatch")
        count += 1
    if not count:
        raise Hold("No image objects")
    return count


def transfer(layout, raw, *, stop_after_first=False):
    registry = Skopeo(rehearsal=True)
    source = "oci:" + str(layout) + ":trial"
    key = digest(raw)

    def inspect():
        values = [registry.read(t + ":trial") for t in TARGETS]
        if any(value not in (None, raw) for value in values):
            raise Hold("Existing tag differs")
        return values

    copied = []
    for i, target in enumerate(TARGETS):
        if inspect()[i] is None:
            copy(source, "docker://" + target + ":trial", "--dest-tls-verify=false")
            copied.append(i)
        if inspect()[i] != raw:
            raise Hold("Unexpected transfer result")
        if stop_after_first:
            if inspect() != [raw, None]:
                raise Hold("Interruption requires fresh targets")
            return copied
    for target in TARGETS:
        with tempfile.TemporaryDirectory() as directory:
            copy(
                "docker://" + target + "@" + key,
                "oci:" + directory + ":readback",
                "--src-tls-verify=false",
            )
            count = compare_blobs(layout, Path(directory))
            print("Verified by digest", target, key, count, "objects", flush=True)
    if inspect() != [raw, raw]:
        raise Hold("Final tag drift")
    return copied


def main():
    if os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or os.getenv("DOCKER_HOST"):
        raise Hold("Disposable hosted runner required")
    app = os.environ["APP"]
    root = Path(os.environ["RUNNER_TEMP"]) / "pairs"
    with tempfile.TemporaryDirectory() as directory:
        layout = Path(directory)
        raw, reports = assemble(
            root,
            layout,
            app,
            os.environ["GITHUB_RUN_ID"],
            os.environ["GITHUB_RUN_ATTEMPT"],
            os.environ["GITHUB_SHA"],
        )
        if transfer(layout, raw, stop_after_first=True) != [0] or transfer(
            layout, raw
        ) != [1]:
            raise Hold("Retry must complete only the missing destination")
        receipt = {
            "app": app,
            "index": digest(raw),
            "platforms": reports,
            "destinations": list(TARGETS),
        }
        Path("transfer.json").write_bytes(encode(receipt))
        print("Verified resumed transfer", app, digest(raw), flush=True)


if __name__ == "__main__":
    main()
