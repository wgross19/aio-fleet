from datetime import datetime, timedelta, timezone

import pytest

from infra.runtime import backup as b

DAY = datetime(2026, 1, 1, 3, tzinfo=timezone.utc)
APP = "honcho-aio"


@pytest.fixture
def storage(tmp_path, monkeypatch):
    def stub(directory, app):
        for part in ("postgres", "state", "redis"):
            (directory / part).mkdir()
        (directory / "postgres/PG_VERSION").write_text("17")
        (directory / "state/key").write_text("saved")
        (directory / "redis/dump.rdb").write_text("data")

    monkeypatch.setattr(b, "snapshot", stub)
    monkeypatch.setattr(b, "command", lambda *_: None)
    base = tmp_path / "backups"
    base.mkdir()
    return base


def test_rotation_and_restore(storage, tmp_path):
    manual = b.create(storage, APP, now=DAY)
    for i in range(50):
        latest = b.create(storage, APP, True, DAY + timedelta(days=i))
    names = b.points(storage)
    assert manual in names
    assert len({b.stamp(n).isocalendar()[:2] for n in names if n != manual}) == 4
    assert all(
        (DAY.date() + timedelta(days=i)) in map(b.stamp, names) for i in range(43, 50)
    )
    assert len(names) == 10
    target = tmp_path / "restore"
    target.mkdir()
    recovered = b.restore(storage / latest, APP, target)
    assert (recovered / "state/key").read_text() == "saved"
    with pytest.raises(ValueError, match="empty"):
        b.restore(storage / latest, APP, target)


def test_partial_failure_cannot_prune(storage, monkeypatch):
    name = b.create(storage, APP, True, DAY)

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(b, "snapshot", fail)
    with pytest.raises(OSError):
        b.create(storage, APP, True, DAY + timedelta(days=30))
    assert list(storage.iterdir()) == [storage / name]


def test_integrity(storage, tmp_path):
    point = storage / b.create(storage, APP)
    with pytest.raises(ValueError, match="identity"):
        b.verify(point, "gbrain-aio")
    target = tmp_path / "recovered"
    target.mkdir()
    secret = point / "payload/state/key"
    secret.write_text("changed")
    with pytest.raises(ValueError, match="checksum"):
        b.restore(point, APP, target)
    assert not list(target.iterdir())
    secret.unlink()
    secret.symlink_to(tmp_path)
    with pytest.raises(ValueError, match="Linked"):
        b.verify(point, APP)
    with pytest.raises(ValueError, match="overlap"):
        b.checked_copy(point, point / "payload/nested")


def test_lock_and_invalid_inputs(storage):
    with b.locked(storage), pytest.raises(BlockingIOError), b.locked(storage):
        pytest.fail()
    for name in ["../etc", "20260231T140000Z-manual", "tmp"]:
        with pytest.raises(ValueError):
            b.stamp(name)
    with pytest.raises(ValueError):
        b.retention([], -1, 0)
