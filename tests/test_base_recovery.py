import io
import re
import tarfile
from pathlib import Path

import pytest
import yaml

from aio_fleet import base_recovery as recovery
from aio_fleet.image_statements import public_reader
from aio_fleet.promotion import Hold


def test_history_has_no_publisher():
    path = Path(__file__).parents[1] / ".github/workflows/base-recovery.yml"
    raw = path.read_text()
    doc = yaml.safe_load(raw)
    assert set(doc[True]) == {"workflow_dispatch", "pull_request"}
    assert doc["permissions"] == {"contents": "read"}
    (job,) = doc["jobs"].values()
    assert "environment" not in job and "permissions" not in job
    assert not any(
        value in raw
        for value in (
            "docker login",
            "--publish",
            "secrets.",
            "id-token",
            "packages:",
            "upload to",
            "docker build",
        )
    )
    assert all(
        re.fullmatch("[^@]+@[a-f0-9]{40}", s["uses"])
        for s in job["steps"]
        if "uses" in s
    )
    assert job["steps"][0]["with"] == {"persist-credentials": False}
    assert recovery.BASE_INDEX in raw and "--preserve-digests" in raw and "--all" in raw
    assert "127.0.0.1:$port" in raw
    assert str(recovery.BASE_RUN) == "32688981673"
    assert recovery.TAG == "s6-3.2.1.0"
    with pytest.raises(Hold):
        public_reader("aio-fleet", "docker.io/dub19/aio-base")


def test_exact_existing_source_only(tmp_path):
    folder = tmp_path / "blobs"
    folder.mkdir()
    raw = b"no"
    (folder / recovery.digest(raw)[7:]).write_bytes(raw)
    with pytest.raises(Hold):
        recovery.pack(folder, tmp_path / "archive")
    assert not (tmp_path / "archive").exists()
    with pytest.raises(Hold):
        recovery.statement_set(
            "aio-fleet",
            recovery.BASE_REVISION,
            "sha256:" + "0" * 64,
            {},
            lambda *_: pytest.fail("unexpected fetch"),
        )
    with pytest.raises(Hold):
        recovery.statement_set(
            "aio-fleet",
            "a" * 40,
            recovery.BASE_INDEX,
            {},
            lambda *_: pytest.fail("unexpected fetch"),
        )


@pytest.mark.parametrize("fault", ["contents", "path", "symlink", "directory", "size"])
def test_malformed_inputs(tmp_path, fault):
    file = tmp_path / ("other" if fault == "path" else "a" * 64)
    if fault == "symlink":
        file.symlink_to("missing")
    elif fault == "directory":
        file.mkdir()
    else:
        file.write_bytes(b"x" if fault != "size" else b"")
    with pytest.raises(Hold):
        recovery.objects(tmp_path)


def test_deterministic_oci_members_and_checksum_before_parsing(tmp_path, monkeypatch):
    raw = recovery.encode({"b": b"two", "a": b"one"})
    assert raw == recovery.encode({"a": b"one", "b": b"two"})
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        assert tar.getnames() == ["blobs", "blobs/sha256", "a", "b"]
        assert all(m.isdir() and m.mode == 0o755 for m in tar.getmembers()[:2])
        assert all(
            m.mtime == 0 and m.isfile() and m.mode == 0o444
            for m in tar.getmembers()[2:]
        )
    path = tmp_path / "test.tar"
    path.write_bytes(raw.ljust(recovery.ARCHIVE_SIZE, b"\0"))
    monkeypatch.setattr(
        tarfile, "open", lambda *a, **kw: pytest.fail("untrusted tar parsed")
    )
    with pytest.raises(Hold, match="hash"):
        recovery.inspect(path, rehearse=True)
