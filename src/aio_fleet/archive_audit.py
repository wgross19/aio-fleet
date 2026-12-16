"""Offline audit of two pinned Actions ZIPs. No registry, image execution or extraction to named paths."""

import argparse
import base64
import hashlib
import json
import re
import tarfile
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

from aio_fleet.candidate_rehearsal import FIXTURES, RUNNERS
from aio_fleet.image_statements import LIMIT, statement_set
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST, SHA

MAX_TAR = 2 * 1024**3
BUILD = {"image.tar": MAX_TAR, "checksum": 128, "index": 128}
REPORT = {"candidate.json": 16384}


@contextmanager
def checked_zip(path, expected, layout):
    with path.open("rb") as stream:
        if (
            not DIGEST.fullmatch(expected)
            or "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest() != expected
        ):
            raise Hold("Artifact digest mismatch")
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            if sorted(archive.namelist()) != sorted(layout):
                raise Hold("Unexpected ZIP contents")
            for entry in archive.infolist():
                if (
                    entry.orig_filename != entry.filename
                    or not 0 < entry.file_size <= layout[entry.filename]
                ):
                    raise Hold("Invalid artifact entry")
            yield archive


def members(tar):
    files = {}
    seen = set()
    for entry in tar:
        name = entry.name
        if name in seen or len(seen) >= 512:
            raise Hold("Duplicate or excessive archive members")
        seen.add(name)
        if entry.isdir() and name in ("blobs", "blobs/sha256"):
            continue
        if (
            not entry.isfile()
            or entry.issparse()
            or entry.size <= 0
            or entry.size > MAX_TAR
            or name not in ("index.json", "oci-layout")
            and not re.fullmatch(r"blobs/sha256/[a-f0-9]{64}", name)
        ):
            raise Hold("Unsupported archive member")
        files[name] = entry
    return files


def check_graph(tar, index, app, arch, run, *, expected=None):
    files = members(tar)
    visited = set()

    def metadata(name):
        if name not in files or files[name].size > LIMIT:
            raise Hold("Missing or oversized metadata")
        return tar.extractfile(files[name]).read()

    def read(kind, key):
        if kind not in ("manifests", "blobs") or not DIGEST.fullmatch(key):
            raise Hold("Invalid object reference")
        return metadata("blobs/sha256/" + key[7:])

    def check(desc):
        key = desc["digest"]
        if not DIGEST.fullmatch(key) or "urls" in desc:
            raise Hold("External or invalid object")
        path = "blobs/sha256/" + key[7:]
        if "data" in desc:
            inline = base64.b64decode(desc["data"], validate=True)
            if (
                len(inline) != desc["size"]
                or key != "sha256:" + hashlib.sha256(inline).hexdigest()
            ):
                raise Hold("Inline data mismatch")
            if path not in files:
                return key
        if path not in files or files[path].size != desc["size"]:
            raise Hold("Missing object or descriptor size mismatch")
        if key not in visited:
            with tar.extractfile(files[path]) as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if key != "sha256:" + actual:
                raise Hold("Object digest mismatch")
            visited.add(key)
        return key

    if json.loads(metadata("oci-layout"))["imageLayoutVersion"] != "1.0.0":
        raise Hold("Unsupported OCI layout")
    root = json.loads(metadata("index.json"))
    if (
        root["schemaVersion"] != 2
        or len(root["manifests"]) != 1
        or check(root["manifests"][0]) != index
    ):
        raise Hold("Archive root differs from build index")
    items = json.loads(read("manifests", index))["manifests"]
    if len(items) != 2:
        raise Hold("Expected one platform and one statement manifest")
    subject = config = None
    for desc in items:
        key = check(desc)
        doc = json.loads(read("manifests", key))
        if doc["schemaVersion"] != 2 or not doc["layers"]:
            raise Hold("Invalid image manifest")
        cfg = check(doc["config"])
        for layer in doc["layers"]:
            check(layer)
        point = desc["platform"]
        if (point["os"], point["architecture"]) == ("linux", arch):
            if subject is not None:
                raise Hold("Duplicate runtime platform")
            subject, config = key, cfg
            runtime = json.loads(read("blobs", config))
            if runtime["architecture"] != arch or runtime["os"] != "linux":
                raise Hold("Unexpected runtime configuration")
    if not subject or len(visited) + 2 != len(files):
        raise Hold("Missing platform or unreferenced object")
    platform = "linux/" + arch
    evidence = statement_set(
        app,
        FIXTURES[app][0] if expected is None else expected,
        index,
        {platform: subject},
        read,
    )[platform]
    if evidence["fleet_run"] != run:
        raise Hold("Different build run")
    return {
        "app": app,
        "platform": platform,
        "config": config,
        "index": index,
        **evidence,
    }, len(visited)


def verify_pair(
    build,
    observation,
    *,
    build_digest,
    report_digest,
    app,
    arch,
    run,
    attempt,
    revision,
):
    if (
        app not in FIXTURES
        or arch not in RUNNERS
        or app == "fastcrw-aio"
        and arch != "amd64"
        or not SHA.fullmatch(revision)
        or not all(re.fullmatch("[1-9][0-9]*", n) for n in (run, attempt))
    ):
        raise Hold("Unexpected rehearsal inputs")
    with checked_zip(observation, report_digest, REPORT) as report:
        observed = json.loads(report.read("candidate.json"))
    with (
        checked_zip(build, build_digest, BUILD) as source,
        tempfile.TemporaryFile() as temp,
    ):
        index = source.read("index").decode("ascii").strip()
        checksum = hashlib.sha256()
        with source.open("image.tar") as image:
            while chunk := image.read(1024 * 1024):
                checksum.update(chunk)
                temp.write(chunk)
        actual = checksum.hexdigest()
        if actual != source.read("checksum").decode(
            "ascii"
        ).strip() or not DIGEST.fullmatch(index):
            raise Hold("Invalid archive digest or index")
        temp.seek(0)
        with tarfile.open(fileobj=temp, mode="r:") as tar:
            facts, count = check_graph(tar, index, app, arch, run)
    facts.update(archive_sha256=actual, attempt=attempt, fleet_revision=revision)
    if observed != facts:
        raise Hold("Qualification receipt does not describe this archive and run")
    return {
        "facts": facts,
        "objects": count,
        "build_zip": build_digest,
        "report_zip": report_digest,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("observation", type=Path)
    for arg in (
        "build-digest",
        "report-digest",
        "app",
        "arch",
        "run",
        "attempt",
        "revision",
    ):
        parser.add_argument("--" + arg, required=True)
    print(json.dumps(verify_pair(**vars(parser.parse_args())), sort_keys=True))


if __name__ == "__main__":
    main()
