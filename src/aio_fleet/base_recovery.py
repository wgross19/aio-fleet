"""Recover the immutable historical overlay. Only loopback writes are possible.

The original Docker Hub graph survived a failed cross-registry push. Its
content and embedded evidence do not count as a successful release.
"""

import argparse
import io
import json
import re
import subprocess
import tarfile
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from aio_fleet import base_transfer as base
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.image_statements import (
    BASE_INDEX,
    BASE_REVISION,
    BASE_RUN,
    statement_set,
)
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import compare_blobs, digest, hash_file
from aio_fleet.sealed_transfer import recover

TAG = "s6-3.2.1.0"
PLATFORMS = {
    "linux/amd64": "sha256:fdd85370b9bdf3ed4b56384b62506065b48f61c80630a8f53c7c33177f0d1b8e",
    "linux/arm64": "sha256:8fc1fab6124edf1ab78241fab004c522132b4af4ba0435d5753bbdc7a1417fc4",
}
COUNT = 14
SIZE = 5353057
ARCHIVE = "sha256:180b7f1d8fde704fb0a7d684e5a913dce2ad8a70267dfcf8ce01905a9149dc37"
ARCHIVE_SIZE = 5376000
EMPTY = digest(b"{}")[7:]
BLOB_PATH = "blobs/sha256/"
PARENTS = ("blobs", "blobs/sha256")


def objects(folder):
    if folder.is_symlink() or not folder.is_dir():
        raise Hold("Expected an isolated blob directory")
    result = {}
    size = 0
    for file in folder.iterdir():
        if (
            file.is_symlink()
            or not file.is_file()
            or not re.fullmatch("[0-9a-f]{64}", file.name)
            or not 0 < file.stat().st_size <= SIZE - size
        ):
            raise Hold("Invalid historical blob path or size")
        raw = file.read_bytes()
        if digest(raw)[7:] != file.name:
            raise Hold("Historical blob changed")
        result[file.name] = raw
        size += len(raw)
    # Some clients omit the canonical inline empty config from the layout.
    # The index and descriptor pin its exact pair of bytes independently.
    result.setdefault(EMPTY, b"{}")
    return result


def encode(files):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        # Include parents before their contents for streaming OCI readers.
        for directory in PARENTS:
            info = tarfile.TarInfo(directory)
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            tar.addfile(info)
        for name, raw in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.mode = 0o444
            info.size = len(raw)
            info.mtime = 0
            tar.addfile(info, io.BytesIO(raw))
    return output.getvalue()


@contextmanager
def checked(blobs):
    if (
        len(blobs) != COUNT
        or BASE_INDEX[7:] not in blobs
        or sum(map(len, blobs.values())) != SIZE
    ):
        raise Hold("Expected the complete pinned overlay")
    with TemporaryDirectory() as tmp:
        store = EvidenceStore(Path(tmp) / "store")
        for name, raw in blobs.items():
            store.ingest(io.BytesIO(raw), "sha256:" + name, len(raw))
        with recover(
            store,
            "aio-fleet",
            BASE_REVISION,
            BASE_RUN,
            BASE_INDEX,
            len(blobs[BASE_INDEX[7:]]),
            PLATFORMS,
        ) as (layout, index, count):
            if count != COUNT or set(blobs) != {
                p.name for p in (layout / "blobs/sha256").iterdir()
            }:
                raise Hold("Unreachable historical bytes")
            evidence = statement_set(
                "aio-fleet",
                BASE_REVISION,
                BASE_INDEX,
                PLATFORMS,
                lambda _, pin: blobs[pin[7:]],
            )
            packed = encode(
                {
                    **{BLOB_PATH + k: v for k, v in blobs.items()},
                    "index.json": (layout / "index.json").read_bytes(),
                    "oci-layout": (layout / "oci-layout").read_bytes(),
                }
            )
            if digest(packed) != ARCHIVE or len(packed) != ARCHIVE_SIZE:
                raise Hold("Expected the reviewed archive fingerprint")
            report = {
                "scope": "historical-recovery",
                "original_result": "failed",
                "source": BASE_REVISION,
                "run": int(BASE_RUN),
                "tag": TAG,
                "index": BASE_INDEX,
                "objects": count,
                "bytes": SIZE,
                "archive": [digest(packed), len(packed)],
                "statements": evidence,
            }
            yield packed, report, layout, index


def pack(blob_dir, out):
    with checked(objects(blob_dir)) as (packed, report, _, _):
        with out.open("xb") as target:
            target.write(packed)
        return report


def unpack(archive):
    if (
        archive.is_symlink()
        or not archive.is_file()
        or archive.stat().st_size != ARCHIVE_SIZE
        or "sha256:" + hash_file(archive) != ARCHIVE
    ):
        raise Hold("Unexpected base archive size or hash")
    blobs = {}
    seen = set()
    # Never extract paths, even in a temporary directory.
    with tarfile.open(archive, "r:") as tar:
        for member in tar:
            name = member.name
            if (
                len(seen) < len(PARENTS)
                and name == PARENTS[len(seen)]
                and member.isdir()
                and member.size == 0
                and not member.pax_headers
            ):
                seen.add(name)
                continue
            if (
                not member.isfile()
                or member.type != tarfile.REGTYPE
                or not 0 < member.size <= SIZE
                or name in seen
                or len(seen) >= COUNT + 2 + len(PARENTS)
                or member.pax_headers
            ):
                raise Hold("Invalid historical archive member")
            seen.add(name)
            if name in ("index.json", "oci-layout"):
                continue
            if not re.fullmatch(BLOB_PATH + "[a-f0-9]{64}", name):
                raise Hold("Unexpected historical archive path")
            raw = tar.extractfile(member).read()
            if len(raw) != member.size or digest(raw)[7:] != name[len(BLOB_PATH) :]:
                raise Hold("Historical archive object changed")
            blobs[name[len(BLOB_PATH) :]] = raw
    return blobs


def inspect(archive, *, rehearse=False):
    with checked(unpack(archive)) as (packed, report, layout, index):
        if archive.read_bytes() != packed or digest(packed)[7:] != hash_file(archive):
            raise Hold("Historical archive differs from canonical bytes")
        if not rehearse:
            return report
        if base.verify_archive(archive, digest(packed)[7:], BASE_INDEX) != index:
            raise Hold("Unexpected overlay archive identity")
        for _ in range(2):
            base.transfer(archive, index, TAG)
        for name in base.LOCAL:
            with TemporaryDirectory() as tmp:
                subprocess.run(
                    [
                        "/usr/bin/skopeo",
                        "copy",
                        "--all",
                        "--preserve-digests",
                        "--src-tls-verify=false",
                        "docker://" + name + "@" + BASE_INDEX,
                        "oci:" + tmp + ":readback",
                    ],
                    check=True,
                    timeout=180,
                )
                if compare_blobs(layout, Path(tmp)) != COUNT:
                    raise Hold("Incomplete recovered overlay")
        return {**report, "rehearsed": 2}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["pack", "inspect", "rehearse"])
    parser.add_argument("archive", type=Path)
    parser.add_argument("--blobs", type=Path)
    args = parser.parse_args()
    if (args.action == "pack") != (args.blobs is not None):
        parser.error("Supply --blobs for pack only")
    result = (
        pack(args.blobs, args.archive)
        if args.action == "pack"
        else inspect(args.archive, rehearse=args.action == "rehearse")
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
