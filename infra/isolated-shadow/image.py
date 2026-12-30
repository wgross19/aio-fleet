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

ZIP = "51e01d0c912f4ca775199a339edf02dbd52ce4f479cb2debf361b25e53b14aa7"
TAR = "6d1661c6fee6bb2e9781604989a4293f4d24634a1d89091dd86cac3b735ad15e"
INDEX = "454f111ec23bc5f6acfec2de8a28df3e528300e9a385ce6dd2e689829e83ac38"
SUBJECT = "b3b487b51c554c74f2a60e6f0b97d58bec666d277903810cef3cd0a6f64b59af"
CONFIG = "cbce4b57bf0bd349cc89a460a31f0401d7ab0fd608ff61cd92c77e491feecb1f"
ORDERED = "48c9ded56f9d0e5666342a63480203318ec9f9f4563335ddfc89eab74a387b53"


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
