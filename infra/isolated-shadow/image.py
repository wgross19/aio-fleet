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

ZIP = "28b1eb5a6cc410aeb6b0e2c5231149813fa0f7493e8e83d968b4d5e5d53bd3a7"
TAR = "871a279c9e554b6cf0053614d75a103ab28c780e75964f9190239d0ea2793919"
INDEX = "63d6ef944e57cb7744cd5c0a5440d4d3b66a2a30db16a9d5a4441395a86edd38"
SUBJECT = "f6aa081e62f037affd1621de5f33df06360b77c8c609cb766532e299c96d0e50"
CONFIG = "76e2938e37cc2b584859283060c4b3c35ffd09df5d4d798da2b9bef1183db279"
ORDERED = "203c62596eb947c3a626855ba5b0848962d90bb2b4714a420fe423c3a0eb322b"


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
        assert len(ids) == len(manifest["layers"]) == 14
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
                            "RepoTags": ["factory/candidate:shadow893"],
                            "Layers": names,
                        }
                    ]
                ).encode(),
            )


if __name__ == "__main__":
    if not __debug__ or not sys.flags.isolated:
        raise SystemExit("use python3 -IB")
    convert(Path(sys.argv[1]), sys.stdout.buffer)
