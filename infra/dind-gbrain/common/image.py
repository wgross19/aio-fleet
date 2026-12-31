"""Verify a pinned GitHub artifact and stream its exact, ordered image to classic Docker."""

import gzip
import hashlib
import io
import json
import struct
import sys
import tarfile
import zipfile
from pathlib import Path

ZIP = "@ZIP@"
TAR = "@TAR@"
INDEX = "@INDEX@"
SUBJECT = "@SUBJECT@"
CONFIG = "@CONFIG@"
ORDERED = "@ORDERED@"


def digest(f):
    return hashlib.file_digest(f, "sha256").hexdigest()


def verify(path):
    with path.open("rb") as f:
        assert digest(f) == ZIP
    with zipfile.ZipFile(path) as z:
        assert sorted(z.namelist()) == ["checksum", "image.tar", "index"]
        with z.open("image.tar") as stream:
            assert digest(stream) == TAR


def convert(path, stream):
    verify(path)
    with (
        zipfile.ZipFile(path) as z,
        z.open("image.tar") as source,
        tarfile.open(fileobj=source, mode="r:") as archive,
    ):

        def blob(pin):
            f = archive.extractfile("blobs/sha256/" + pin)
            assert digest(f) == pin
            f.seek(0)
            return f

        def get(pin):
            with blob(pin) as f:
                return json.load(f)

        assert (
            json.load(archive.extractfile("index.json"))["manifests"][0]["digest"]
            == "sha256:" + INDEX
        )
        assert get(INDEX)["manifests"][0]["digest"] == "sha256:" + SUBJECT
        manifest = get(SUBJECT)
        assert manifest["config"]["digest"] == "sha256:" + CONFIG
        cfg = get(CONFIG)
        assert cfg["architecture"] == "amd64" and cfg["os"] == "linux"
        ids = cfg["rootfs"]["diff_ids"]
        assert hashlib.sha256(("\n".join(ids) + "\n").encode()).hexdigest() == ORDERED
        assert len(ids) == len(manifest["layers"]) > 0
        with tarfile.open(fileobj=stream, mode="w|") as result:

            def emit(name, f, size):
                info = tarfile.TarInfo(name)
                info.size = size
                result.addfile(info, f)

            def write(name, data):
                emit(name, io.BytesIO(data), len(data))

            write(CONFIG + ".json", blob(CONFIG).read())
            names = []
            for item, diff in zip(manifest["layers"], ids, strict=True):
                assert (
                    item["mediaType"] == "application/vnd.oci.image.layer.v1.tar+gzip"
                )
                name = diff[7:] + "/layer.tar"
                with blob(item["digest"][7:]) as f:
                    f.seek(-4, 2)
                    size = struct.unpack("<I", f.read(4))[0]
                    f.seek(0)
                    with gzip.GzipFile(fileobj=f) as layer:
                        assert "sha256:" + digest(layer) == diff
                        assert layer.tell() == size
                        layer.seek(0)
                        emit(name, layer, size)
                names.append(name)
            write(
                "manifest.json",
                json.dumps(
                    [
                        {
                            "Config": CONFIG + ".json",
                            "RepoTags": ["factory/candidate:offline"],
                            "Layers": names,
                        }
                    ]
                ).encode(),
            )


if __name__ == "__main__":
    if not __debug__ or not sys.flags.isolated:
        raise SystemExit("use python3 -IB")
    convert(Path(sys.argv[1]), sys.stdout.buffer)
