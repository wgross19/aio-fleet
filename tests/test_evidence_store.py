"""Exercise escrow with real filesystem writes and fault injection."""

import hashlib
import io
import os
import stat
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest

from aio_fleet.evidence_store import BLOCK, EvidenceStore, Hold


def pin(data):
    return "sha256:" + hashlib.sha256(data).hexdigest(), len(data)


@pytest.fixture
def store(tmp_path):
    return EvidenceStore(tmp_path / "escrow")


def test_stream_exact_archive(store):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("image.tar", b"f" * (BLOCK * 2))
    raw = data.getvalue()

    class Partial(io.BytesIO):
        def read(self, size=-1):
            assert 0 < size <= BLOCK
            return super().read(min(size, 51203))

    key = pin(raw)
    path = store.ingest(Partial(raw), *key)
    assert stat.S_IMODE(path.stat().st_mode) == 0o400
    identity = path.stat().st_ino
    assert store.ingest(io.BytesIO(raw), *key) == path
    assert path.stat().st_ino == identity
    reopened = EvidenceStore(store.root)
    assert reopened.verify(*key) == path
    with reopened.open(*key) as stream:
        assert stream.tell() == 0 and not stream.writable()
        assert stream.read() == raw
        with zipfile.ZipFile(stream) as z:
            assert z.namelist() == ["image.tar"]


def test_canonical_receipt_and_binding(store):
    expected = b'{"a":[1,true],"z":null}'
    record = store.receipt({"z": None, "a": [1, True]})
    assert record == pin(expected) == store.receipt({"a": [1, True], "z": None})
    name = "gbrain-aio.v1.0-aio.1"
    path = store.bind(name, *record)
    identity = path.stat().st_ino
    assert store.bind(name, *record).stat().st_ino == identity
    with pytest.raises(Hold):
        store.bind(name, *store.receipt({"alternative": True}))
    assert store.resolve(name) == record
    with store.open(*record) as stream:
        assert stream.read() == expected


@pytest.mark.parametrize(
    "doc", [None, [], {"bad": float("nan")}, {"a": {1: "x"}}, {"bad": (1,)}]
)
def test_reject_ambiguous_json(store, doc):
    with pytest.raises(Hold):
        store.receipt(doc)


@pytest.mark.parametrize(
    "name", ["", ".", "..", "a/b", "../a", "/a", "x\n", "a\\b", "a" * 129, None]
)
def test_unsafe_binding_name(store, name):
    with pytest.raises(Hold):
        store.bind(name, *store.receipt({"test": True}))
    with pytest.raises(Hold):
        store.resolve(name)


@pytest.mark.parametrize(
    "bad", ["a" * 64, "sha256:" + "A" * 64, "sha256:../file", "x\0", None]
)
def test_invalid_digest(store, bad):
    with pytest.raises(Hold):
        store.ingest(io.BytesIO(b"x"), bad, 1)
    with pytest.raises(Hold):
        store.open(bad, 1)


@pytest.mark.parametrize("size", [0, -1, True, 1.0, "1", 2**63])
def test_invalid_size(store, size):
    with pytest.raises(Hold):
        store.ingest(io.BytesIO(b"x"), pin(b"x")[0], size)


@pytest.mark.parametrize("data", [b"", b"ab", b"abcx", b"xyz"])
def test_invalid_stream_never_visible(store, data):
    key = pin(b"abc")
    with pytest.raises(Hold):
        store.ingest(io.BytesIO(data), *key)
    with pytest.raises(Hold):
        store.bind("release", *key)
    assert not list((store.root / "objects").iterdir())


def test_corrupt_object_fails_closed(store):
    raw = b"proof"
    key = pin(raw)
    path = store.ingest(io.BytesIO(raw), *key)
    store.bind("release", *key)
    path.chmod(0o600)
    path.write_bytes(b"wrong")
    with pytest.raises(Hold):
        store.resolve("release")
    with pytest.raises(Hold):
        store.ingest(io.BytesIO(raw), *key)
    assert path.read_bytes() == b"wrong"
    path.write_bytes(b"cut")
    with pytest.raises(Hold):
        store.verify(*key)


def test_damaged_binding_or_copied_name(store):
    key = store.receipt({"number": 1})
    path = store.bind("release", *key)
    (path.parent / "copy").write_bytes(path.read_bytes())
    with pytest.raises(Hold):
        store.resolve("copy")
    new = store.receipt({"number": 2})
    path.chmod(0o600)
    path.write_bytes(path.read_bytes().replace(key[0].encode(), new[0].encode()))
    with pytest.raises(Hold):
        store.resolve("release")
    with pytest.raises(Hold):
        store.bind("release", *new)


def test_symlink_ancestor_or_section(store, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(store.root, target_is_directory=True)
    with pytest.raises(Hold):
        EvidenceStore(alias)
    with pytest.raises(Hold):
        EvidenceStore(alias / "other")
    assert not (store.root / "other").exists()
    section = store.root / "objects"
    real = tmp_path / "real"
    section.rename(real)
    section.symlink_to(real, target_is_directory=True)
    with pytest.raises(Hold):
        store.receipt({"ok": True})
    assert not list(real.iterdir())


def test_no_special_files(store, tmp_path):
    raw = b"abc"
    key = pin(raw)
    path = store.ingest(io.BytesIO(raw), *key)
    name = store.bind("release", *key)
    for item in (path, name):
        copy = tmp_path / item.name
        item.rename(copy)
        item.symlink_to(copy)
    with pytest.raises(Hold):
        store.open(*key)
    with pytest.raises(Hold):
        store.ingest(io.BytesIO(raw), *key)
    with pytest.raises(Hold):
        store.resolve("release")
    path.unlink()
    os.mkfifo(path)
    with pytest.raises(Hold):
        store.verify(*key)


@pytest.mark.parametrize("after", [False, True])
def test_interrupted_commit_can_retry(store, monkeypatch, after):
    raw = b"original"
    key = pin(raw)
    link = os.link

    def interrupted(*args, **kwargs):
        if after:
            link(*args, **kwargs)
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", interrupted)
        with pytest.raises(Hold):
            store.ingest(io.BytesIO(raw), *key)
    assert len(list((store.root / "objects").iterdir())) == int(after)
    if after:
        assert store.verify(*key).read_bytes() == raw
    assert store.ingest(io.BytesIO(raw), *key).read_bytes() == raw


def test_concurrent_ingest_and_conflicting_bindings(store):
    barrier = threading.Barrier(6, timeout=15)

    def write(i):
        local = EvidenceStore(store.root)
        raw = bytes([i % 2]) * 100000
        key = pin(raw)
        barrier.wait()
        local.ingest(io.BytesIO(raw), *key)
        barrier.wait()
        try:
            local.bind("one", *key)
        except Hold:
            return None
        return key

    with ThreadPoolExecutor(max_workers=6) as workers:
        results = list(workers.map(write, range(6)))
    winner = store.resolve("one")
    assert results.count(winner) == results.count(None) == 3
    assert len(list((store.root / "objects").iterdir())) == 2
    assert len(list((store.root / "bindings").iterdir())) == 1


@pytest.mark.parametrize("sync_directory", [False, True])
def test_failed_sync_is_not_acknowledged(store, monkeypatch, sync_directory):
    sync = os.fsync
    raw = b"archive"
    key = pin(raw)

    def fail_sync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode) == sync_directory:
            raise OSError("device error")
        sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail_sync)
        with pytest.raises(Hold):
            store.ingest(io.BytesIO(raw), *key)
    if not sync_directory:
        with pytest.raises(Hold):
            store.verify(*key)
    assert store.ingest(io.BytesIO(raw), *key).read_bytes() == raw


def test_reader_keeps_verified_identity(store):
    raw = b"verified"
    key = pin(raw)
    path = store.ingest(io.BytesIO(raw), *key)
    with store.open(*key) as reader:
        path.rename(path.parent / "moved")
        path.write_bytes(b"tampered")
        assert reader.read() == raw
        with pytest.raises(Hold):
            store.open(*key)


@pytest.mark.parametrize("part", [".", "bindings", "objects"])
def test_require_private_storage(store, part):
    (store.root / part).chmod(0o755)
    with pytest.raises(Hold, match="Private"):
        EvidenceStore(store.root)


def test_read_only_objects_need_no_binding_directory(store, tmp_path):
    key = store.receipt({"trial": True})
    bindings = store.root / "bindings"
    bindings.rmdir()
    reader = EvidenceStore(store.root, read_only=True)
    assert reader.verify(*key) == store.verify(*key)
    with pytest.raises(Hold):
        reader.resolve("absent")
    with pytest.raises(Hold):
        reader.bind("forbidden", *key)
    with pytest.raises(Hold):
        reader.receipt({"other": True})
    assert not bindings.exists()
    assert len(list((store.root / "objects").iterdir())) == 1
    bindings.symlink_to(tmp_path / "missing")
    with pytest.raises(Hold):
        EvidenceStore(store.root, read_only=True)
    with pytest.raises(Hold):
        EvidenceStore(tmp_path / "missing", read_only=True)
    assert not (tmp_path / "missing").exists()
