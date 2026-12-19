import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from infra.runtime import backup as b

DAY = datetime(2026, 1, 1, 3, tzinfo=UTC)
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


def test_live_service_sockets_are_ephemeral(tmp_path, monkeypatch):
    import os
    import socket

    monkeypatch.chdir(tmp_path)
    src = tmp_path / "state"
    src.mkdir()
    (src / "persist").write_text("keep")
    with socket.socket(socket.AF_UNIX) as endpoint:
        endpoint.bind("state/runtime.sock")
        with pytest.raises(ValueError, match="special"):
            b.checked_copy(src, tmp_path / "user-data")
        target = tmp_path / "copy"
        b.checked_copy(src, target, live_service=True)
        assert (target / "persist").read_text() == "keep"
        assert not (target / "runtime.sock").exists()
        assert (src / "runtime.sock").is_socket()
        (src / "link").symlink_to("runtime.sock")
        with pytest.raises(ValueError, match="Linked"):
            b.checked_copy(src, tmp_path / "linked", live_service=True)
        (src / "link").unlink()
        os.mkfifo(src / "pipe")
        with pytest.raises(ValueError, match="special"):
            b.checked_copy(src, tmp_path / "fifo", live_service=True)


@pytest.fixture
def brain_points(tmp_path, monkeypatch):
    def snapshot(target, app):
        assert app == b.GBRAIN
        for folder in ("brain", "postgres", "state", "caddy"):
            (target / folder).mkdir()
        (target / "postgres/PG_VERSION").write_text("17")
        (target / "brain/fixture.md").write_text("synthetic")
        key = target / "state/.private"
        key.write_text("fixture")
        key.chmod(0o600)

    runtime = tmp_path / "run"
    (runtime / "gbrain-aio").mkdir(parents=True)
    (runtime / "gbrain-aio-clients-ready").touch()
    (runtime / "gbrain-aio/ready").write_text("default\n")
    (runtime / "gbrain-aio/source").write_text("default\n")
    (runtime / "gbrain-aio/path").write_text("/source/brain\n")
    (runtime / "gbrain-aio/backup-writer.json").write_text("synthetic")
    (runtime / "gbrain-aio/verified").touch()
    home = tmp_path / "scheduled-home"
    (home / ".gbrain").mkdir(parents=True)
    trees = {"state": home, "caddy": tmp_path / "tls", "brain": tmp_path / "documents"}
    for name in (
        home / "runtime.env",
        home / ".gbrain/config.json",
        home / ".gbrain/persistence/host.json",
        home / ".gbrain/persistence/source-parent-reservation.json",
        trees["brain"] / ".gbrain-owner.json",
        *(trees["caddy"] / "certs" / f"{stem}.pem" for stem in ("key", "cert", "ca")),
    ):
        name.parent.mkdir(parents=True, exist_ok=True)
        name.write_text("synthetic")

    def healthy(args, **kwargs):
        if args[0] == "gosu":
            assert args == ["gosu", "gbrain", "/usr/local/bin/gbrain-backup-ready"]
            assert kwargs["env"] == {"PATH": "/usr/local/bin:/usr/sbin:/usr/bin:/bin"}
            assert kwargs["timeout"] == 40 and kwargs["check"] is False
            for stream in ("stdin", "stdout", "stderr"):
                assert kwargs[stream] == b.subprocess.DEVNULL
            return b.subprocess.CompletedProcess(args, 0)
        assert args[:4] == ["/usr/bin/curl", "-q", "--noproxy", "*"]
        assert args[args.index("--cacert") + 1] == trees["caddy"] / "certs/ca.pem"
        assert "-k" not in args and "-L" not in args
        assert args[-1] == "https://127.0.0.1:3132/health"
        assert kwargs["env"] == {"PATH": "/usr/bin:/bin"} and kwargs["timeout"] == 6
        return b.subprocess.CompletedProcess(args, 0, stdout=b"200")

    monkeypatch.setattr(b, "RUN", runtime)
    monkeypatch.setattr(b, "gbrain_trees", lambda: trees)
    monkeypatch.setattr(b.subprocess, "run", healthy)
    monkeypatch.setattr(b, "snapshot", snapshot)
    monkeypatch.setattr(b, "command", lambda *_: None)
    monkeypatch.setenv("AIO_BACKUP_DAILY", "7")
    monkeypatch.setenv("AIO_BACKUP_WEEKLY", "4")
    base = tmp_path / "points"
    base.mkdir()
    return base


@pytest.mark.parametrize(
    "fault",
    [
        "unregistered",
        "clients",
        "verified",
        "empty",
        "link",
        "alias",
        "awaiting-import",
        "need-first-sync",
        "need-first-doctor",
        "need-graph-backfill",
        "aio-migration.json",
        "dead",
        "tls",
        "redirect",
        "held",
        "restart-probe",
        "state/runtime.env",
        "state/.gbrain/config.json",
        "state/.gbrain/persistence/host.json",
        "state/.gbrain/persistence/source-parent-reservation.json",
        "brain/.gbrain-owner.json",
        "caddy/certs/ca.pem",
        "caddy/certs/cert.pem",
        "caddy/certs/key.pem",
    ],
)
def test_unsettled_gbrain_suppresses_schedule_only(
    brain_points, tmp_path, monkeypatch, fault
):
    run = b.RUN / "gbrain-aio"
    ready, verified = run / "ready", run / "verified"
    if fault == "unregistered":
        ready.unlink()
        verified.unlink()
    elif fault == "clients":
        (b.RUN / "gbrain-aio-clients-ready").unlink()
    elif fault == "verified":
        verified.unlink()
    elif fault == "empty":
        ready.write_bytes(b"")
    elif fault == "link":
        verified.unlink()
        verified.symlink_to(b.RUN / "gbrain-aio-clients-ready")
    elif fault == "alias":
        (run / "copy").hardlink_to(ready)
    elif fault == "awaiting-import":
        (run / fault).symlink_to("missing")
    elif "/" in fault:
        label, name = fault.split("/", 1)
        (b.gbrain_trees()[label] / name).unlink()
    elif fault in ("dead", "tls", "redirect", "held", "restart-probe"):

        def changed(args, **kwargs):
            if fault == "restart-probe":
                ready.rename(run / "prior")
                ready.write_text("default\n")
            code = {"tls": 60, "dead": 7}.get(fault, 0)
            reply = {"redirect": b"302", "held": b"503"}.get(fault, b"200")
            return b.subprocess.CompletedProcess(args, code, stdout=reply)

        monkeypatch.setattr(b.subprocess, "run", changed)
    else:
        (b.gbrain_trees()["state"] / ".gbrain" / fault).touch()
    with pytest.raises(ValueError, match="not ready"):
        b.create(brain_points, b.GBRAIN, True, DAY)
    assert not list(brain_points.iterdir())
    point = brain_points / b.create(brain_points, b.GBRAIN, now=DAY)
    b.verify(point, b.GBRAIN)
    output = tmp_path / "stage"
    output.mkdir()
    assert b.restore(point, b.GBRAIN, output).is_dir()


@pytest.mark.parametrize(
    "fault", ["snapshot", "restart", "retained", "first-expiry", "second-expiry"]
)
def test_schedule_stops_when_gbrain_is_held(brain_points, monkeypatch, fault):
    base = brain_points
    first = b.create(base, b.GBRAIN, True, DAY)
    second = b.create(base, b.GBRAIN, True, DAY + timedelta(days=1))
    monkeypatch.setenv("AIO_BACKUP_DAILY", "2" if fault == "retained" else "1")
    monkeypatch.setenv("AIO_BACKUP_WEEKLY", "1")
    ready = b.RUN / "gbrain-aio/ready"
    original, verify, remove = b.snapshot, b.verify, b.shutil.rmtree

    def snapshot(root, app):
        original(root, app)
        if fault == "snapshot":
            ready.unlink()
        elif fault == "restart":
            ready.rename(ready.with_name("previous"))
            ready.write_text("default\n")

    def checked(point, app):
        proof = verify(point, app)
        if point.name == second and fault in ("retained", "first-expiry"):
            ready.unlink()
        return proof

    def expire(point, *args, **kwargs):
        remove(point, *args, **kwargs)
        if point == base / first and fault == "second-expiry":
            ready.unlink()

    monkeypatch.setattr(b, "snapshot", snapshot)
    monkeypatch.setattr(b, "verify", checked)
    monkeypatch.setattr(b.shutil, "rmtree", expire)
    with pytest.raises(ValueError, match="not ready|restarted"):
        b.create(base, b.GBRAIN, True, DAY + timedelta(days=2))
    kept = b.points(base)
    assert (first in kept) == (fault != "second-expiry")
    assert second in kept
    assert (kept[-1] != second) == (fault not in ("snapshot", "restart"))
    for name in kept:
        verify(base / name, b.GBRAIN)


@pytest.mark.parametrize("unregistered", [True, False])
def test_guard_runs_inside_each_hourly_schedule(
    brain_points, monkeypatch, unregistered
):
    import sys
    from pathlib import Path

    root = brain_points
    ready = b.RUN / "gbrain-aio/ready"
    if unregistered:
        ready.unlink()
    ticks = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return DAY + timedelta(days=len(ticks))

    def pause(seconds):
        assert not ticks and seconds == 3600
        ticks.append(seconds)
        ready.unlink()

    monkeypatch.setenv("AIO_BACKUP_ENABLED", "true")
    monkeypatch.setattr(b, "ROOT", root)
    monkeypatch.setattr(b, "mount", lambda _: True)
    monkeypatch.setattr(sys, "argv", ["backup", b.GBRAIN, "schedule"])
    monkeypatch.setattr(b.os, "umask", lambda _: None)
    monkeypatch.setattr(b, "datetime", Clock)
    monkeypatch.setattr(b.time, "sleep", pause)
    info = mountinfo(root, "/data/backups")
    read = Path.read_text
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda p: info if p == Path("/proc/self/mountinfo") else read(p),
    )
    with pytest.raises(ValueError, match="not ready"):
        b.main()
    assert len(b.points(root / b.GBRAIN)) == len(ticks) == int(not unregistered)


@pytest.mark.parametrize("fault", ["clock", "corrupt", "extra", "invalid", "link"])
def test_gbrain_preflights_every_removal(brain_points, monkeypatch, fault):
    base = brain_points
    manual = b.create(base, b.GBRAIN, now=DAY)
    first = b.create(base, b.GBRAIN, True, DAY)
    second = b.create(
        base, b.GBRAIN, True, DAY + timedelta(days=9 if fault == "clock" else 1)
    )
    monkeypatch.setenv("AIO_BACKUP_DAILY", "0" if fault == "invalid" else "1")
    monkeypatch.setenv("AIO_BACKUP_WEEKLY", "1")
    target = base / second
    if fault == "corrupt":
        (target / "payload/brain/fixture.md").write_text("changed")
    elif fault == "extra":
        (target / "unrelated").write_text("preserve")
    elif fault == "link":
        (target / "manifest.json").unlink()
        (target / "manifest.json").symlink_to(base / first / "manifest.json")
    with pytest.raises(ValueError):
        b.create(base, b.GBRAIN, True, DAY + timedelta(days=3))
    assert {first, second, manual} <= set(b.points(base))
    if fault in ("clock", "invalid"):
        assert len(b.points(base)) == 3
    if fault == "extra":
        assert (target / "unrelated").read_text() == "preserve"


def test_damaged_retained_point_cannot_displace_healthy_backup(
    brain_points, monkeypatch
):
    monkeypatch.setenv("AIO_BACKUP_DAILY", "2")
    monkeypatch.setenv("AIO_BACKUP_WEEKLY", "1")
    oldest = b.create(brain_points, b.GBRAIN, True, DAY)
    recent = b.create(brain_points, b.GBRAIN, True, DAY + timedelta(days=1))
    (brain_points / recent / "payload/brain/fixture.md").write_text("damaged")
    with pytest.raises(ValueError, match="checksum"):
        b.create(brain_points, b.GBRAIN, True, DAY + timedelta(days=2))
    first, second, new = b.points(brain_points)
    assert (first, second) == (oldest, recent)
    for point in (first, new):
        b.verify(brain_points / point, b.GBRAIN)


@pytest.mark.parametrize(
    "daily, weekly",
    [("", ""), ("365", "104"), ("0", "1"), ("1", "105"), ("1", "-1"), ("1", "input")],
)
def test_gbrain_retention_bounds(monkeypatch, daily, weekly):
    monkeypatch.setenv("AIO_BACKUP_DAILY", daily)
    monkeypatch.setenv("AIO_BACKUP_WEEKLY", weekly)
    if daily in ("", "365"):
        assert b.gbrain_limits() == ((7, 4) if not daily else (365, 104))
    else:
        with pytest.raises(ValueError, match="Invalid retention settings"):
            b.gbrain_limits()


def test_gbrain_manual_and_matching_restore_survive_rotation(
    brain_points, tmp_path, monkeypatch
):
    base = brain_points
    monkeypatch.setenv("AIO_BACKUP_DAILY", "1")
    monkeypatch.setenv("AIO_BACKUP_WEEKLY", "1")
    manual = b.create(base, b.GBRAIN, now=DAY)
    b.create(base, b.GBRAIN, True, DAY)
    latest = b.create(base, b.GBRAIN, True, DAY + timedelta(days=1))
    assert b.points(base) == [manual, latest]
    output = tmp_path / "restore"
    output.mkdir()
    target = b.restore(base / manual, b.GBRAIN, output)
    assert (target / "brain/fixture.md").read_text() == "synthetic"
    assert (target / "state/.private").stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match="empty"):
        b.restore(base / latest, b.GBRAIN, output)


def mountinfo(path, root, device="8:1", flags="rw"):
    escaped = str(path).replace(" ", r"\040")
    return f"15 1 {device} {root} {escaped} {flags},relatime - ext4 test rw\n"


@pytest.mark.parametrize(
    "fault",
    [
        "same",
        "ancestor",
        "child",
        "restore",
        "backup-child",
        "nested",
        "stacked",
        "readonly",
        "readonly-lock",
        "missing",
        "inode",
        "unrelated",
        "other-device",
        "sibling",
        "malformed",
    ],
)
def test_gbrain_mount_identity(tmp_path, monkeypatch, fault):
    app = tmp_path / "actual storage"
    app.mkdir()
    monkeypatch.setenv("AIO_APPDATA", str(app))
    for name in ("ROOT", "RESTORE"):
        dst = tmp_path / name
        dst.mkdir()
        monkeypatch.setattr(b, name, dst)
    root = {
        "same": "/srv/files",
        "ancestor": "/srv",
        "child": "/srv/files/sub",
        "other-device": "/srv/files",
        "sibling": "/srv/files2",
    }.get(fault, "/srv/copies")
    info = mountinfo(app, "/srv/files")
    info += mountinfo(
        b.ROOT,
        root,
        "8:3" if fault == "other-device" else "8:1",
        flags="ro" if fault == "readonly-lock" else "rw",
    )
    if fault != "missing":
        dest = {"restore": "/srv/files/recovery", "backup-child": root + "/input"}.get(
            fault, "/srv/out"
        )
        info += mountinfo(b.RESTORE, dest, flags="ro" if fault == "readonly" else "rw")
    if fault == "stacked":
        info += mountinfo(b.ROOT, "/another")
    if fault == "nested":
        info += mountinfo(b.ROOT / "sub", "/unrelated")
    if fault == "malformed":
        info += "broken input"
    if fault == "inode":
        monkeypatch.setattr(
            type(app), "samefile", lambda left, right: left == b.ROOT and right == app
        )
    if fault in ("unrelated", "other-device", "sibling"):
        b.separate_gbrain_storage(info, "restore")
    else:
        with pytest.raises(ValueError):
            b.separate_gbrain_storage(info, "restore")


def test_gbrain_refuses_overlap_before_lock_or_permission_change(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    app = tmp_path / "active"
    root = app / "target"
    root.mkdir(parents=True)
    monkeypatch.setenv("AIO_APPDATA", str(app))
    monkeypatch.setattr(b, "ROOT", root)
    monkeypatch.setattr(b, "mount", lambda _: True)
    monkeypatch.setattr(sys, "argv", ["backup", b.GBRAIN, "create"])
    monkeypatch.setattr(b.os, "umask", lambda _: None)
    info = mountinfo(root, "/data/live/target") + mountinfo(app, "/data/live")
    monkeypatch.setattr(Path, "read_text", lambda _: info)
    with pytest.raises(ValueError, match="overlap"):
        b.main()
    assert not list(root.iterdir())


@pytest.mark.parametrize(
    "operation,existing", [("list", False), ("create", False), ("create", True)]
)
def test_gbrain_never_widens_an_existing_backup_folder(
    brain_points, monkeypatch, operation, existing
):
    import sys
    from pathlib import Path

    root = brain_points
    base = root / b.GBRAIN
    if existing:
        base.mkdir(mode=0o700)
    monkeypatch.delenv("AIO_APPDATA", raising=False)
    monkeypatch.setattr(b, "ROOT", root)
    monkeypatch.setattr(b, "mount", lambda _: True)
    monkeypatch.setattr(sys, "argv", ["backup", b.GBRAIN, operation])
    monkeypatch.setattr(b.os, "umask", lambda _: None)
    info = mountinfo(root, "/data/backups")
    read = Path.read_text
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda p: info if p == Path("/proc/self/mountinfo") else read(p),
    )
    b.main()
    if operation == "list":
        assert not base.exists()
    else:
        assert base.stat().st_mode & 0o777 == (0o700 if existing else 0o711)
        assert len(b.points(base)) == 1


def test_gbrain_restores_existing_manifest_without_copying_unrelated_files(
    brain_points, tmp_path
):
    point = brain_points / b.create(brain_points, b.GBRAIN, now=DAY)
    (point / "untracked").write_text("supplement")
    destination = tmp_path / "output"
    destination.mkdir()
    target = b.restore(point, b.GBRAIN, destination)
    assert (point / "untracked").read_text() == "supplement"
    assert not (target / "untracked").exists()
    assert (target / "brain/fixture.md").read_text() == "synthetic"


@pytest.mark.parametrize("change", ["database", "later-tree", None])
def test_gbrain_snapshot_brackets_all_files(tmp_path, monkeypatch, change):
    trees = {k: tmp_path / k for k in ("state", "caddy", "brain")}
    for path in trees.values():
        path.mkdir()
        (path / "probe").write_text("before")
    output = tmp_path / "target"
    output.mkdir()

    def command(*args):
        if any(str(arg).endswith("pg_basebackup") for arg in args):
            assert args[: len(b.LOCAL_PG)] == b.LOCAL_PG
            start = args.index("-h")
            assert args[start : start + 6] == (
                "-h",
                "/run/postgresql",
                "-p",
                "5432",
                "-U",
                "postgres",
            )
            (output / "postgres/PG_VERSION").write_text("17")
            if change == "database":
                (trees["brain"] / "probe").write_text("after")

    original = b.checked_copy

    def copy(src, dest, **kwargs):
        data = original(src, dest, **kwargs)
        if src == trees["brain"] and change == "later-tree":
            (trees["state"] / "probe").write_text("after")
        return data

    monkeypatch.setattr(b, "gbrain_trees", lambda: trees)
    monkeypatch.setattr(b, "check_gbrain_cluster", lambda _: None)
    monkeypatch.setattr(b.shutil, "chown", lambda *a, **kwargs: None)
    monkeypatch.setattr(b, "command", command)
    monkeypatch.setattr(b, "checked_copy", copy)
    if change:
        with pytest.raises(ValueError, match="Files changed"):
            b.snapshot(output, b.GBRAIN)
    else:
        b.snapshot(output, b.GBRAIN)
        for label in trees:
            assert (output / label / "probe").read_text() == "before"


@pytest.mark.parametrize("layout", ["split", "combined", "custom", "double", "absent"])
def test_gbrain_snapshot_uses_real_declared_mappings(monkeypatch, layout):
    from pathlib import Path

    monkeypatch.setenv(
        "AIO_APPDATA", {"combined": "/data/aio", "custom": "/custom"}.get(layout, "")
    )
    monkeypatch.setattr(Path, "exists", lambda _: False)

    def mounted(p):
        if layout == "double":
            return True
        if layout == "absent":
            return False
        return p == ("/my-brain" if layout == "split" else "/source/brain")

    monkeypatch.setattr(b, "mount", mounted)
    if layout in ("double", "absent"):
        with pytest.raises(ValueError, match="one persistent brain"):
            b.gbrain_trees()
        return
    trees = b.gbrain_trees()
    prefix = {"combined": "/data/aio", "custom": "/custom"}.get(layout)
    assert trees["state"] == Path(
        prefix + "/gbrain-home" if prefix else "/var/lib/gbrain"
    )
    assert trees["caddy"] == Path(prefix + "/caddy" if prefix else "/config/caddy")
    assert trees["brain"] == Path("/my-brain" if layout == "split" else "/source/brain")


@pytest.mark.parametrize(
    "fault",
    [None, "tablespace", "pg_tblspc", "pg_wal", "missing", "catalog", "cluster"],
)
def test_gbrain_uses_local_cluster_without_extra_tablespaces(
    tmp_path, monkeypatch, fault
):
    from types import SimpleNamespace

    root = tmp_path.resolve()
    data = root / "data/postgres"
    data.mkdir(parents=True)
    for folder in ("pg_tblspc", "pg_wal"):
        path = data / folder
        if fault == folder:
            path.symlink_to(root)
        elif fault != "missing":
            path.mkdir()
    if fault == "tablespace":
        (data / "pg_tblspc/123").touch()
    for k in ("PGSERVICE", "PGHOSTADDR", "PGPORT", "PGSERVICEFILE", "PGOPTIONS"):
        monkeypatch.setenv(k, "do-not-use")

    def command(args, **kwargs):
        assert fault in (None, "catalog", "cluster")
        assert args[:4] == ["gosu", "postgres", "/usr/bin/env", "-i"]
        assert "do-not-use" not in str(args) and kwargs["check"]
        assert "pg_tablespace" in args[-1] and "data_directory" in args[-1]
        assert "-XAtqw" in args and args[
            args.index("-h") : args.index("-h") + 6
        ] == list(b.SOCKET)
        output = (
            "/elsewhere|0"
            if fault == "cluster"
            else f"{data}|{int(fault == 'catalog')}"
        )
        return SimpleNamespace(stdout=output + "\n")

    monkeypatch.setattr(b.subprocess, "run", command)
    if fault:
        with pytest.raises(ValueError, match="tablespaces"):
            b.check_gbrain_cluster(root / "gbrain-home")
    else:
        b.check_gbrain_cluster(root / "gbrain-home")


@pytest.mark.parametrize(
    "fault",
    [
        "permissions",
        "owner",
        "group",
        "mode",
        "schema",
        "missing",
        "point",
        "manifest",
        "hardlink",
        "manifest-link",
        "setuid",
        "setgid",
        "capability",
        "link",
    ],
)
def test_gbrain_ownership_is_required_before_staging(
    brain_points, tmp_path, monkeypatch, fault
):
    point = brain_points / b.create(brain_points, b.GBRAIN, now=DAY)
    manifest = point / "manifest.json"
    doc = json.loads(manifest.read_bytes())
    assert doc["schema"] == 2
    assert set(doc["attributes"]) == {".", *doc["files"]}
    assert doc["attributes"]["."][2] == 0o700
    target = point / "payload/state/.private"
    if fault in ("owner", "group", "mode"):
        doc["attributes"]["state/.private"][
            ["owner", "group", "mode"].index(fault)
        ] += 1
    elif fault == "missing":
        del doc["attributes"]
    elif fault == "schema":
        doc["schema"] = 1
    elif fault == "point":
        point.chmod(0o755)
    elif fault == "manifest":
        manifest.chmod(0o644)
    elif fault == "capability":
        monkeypatch.setattr(
            b.os, "listxattr", lambda *a, **k: ["security.capability"], raising=False
        )
    elif fault == "link":
        target.unlink()
        target.symlink_to(tmp_path)
    elif fault in ("hardlink", "manifest-link"):
        (tmp_path / "alias").hardlink_to(target if fault == "hardlink" else manifest)
    else:
        target.chmod({"permissions": 0o644, "setuid": 0o4700, "setgid": 0o2700}[fault])
    if fault in ("owner", "group", "mode", "missing", "schema"):
        manifest.write_text(json.dumps(doc))
    restore = tmp_path / "restore"
    restore.mkdir()
    monkeypatch.setattr(
        b.os, "fchown", lambda *a: pytest.fail("unsafe ownership change")
    )
    with pytest.raises(ValueError):
        b.restore(point, b.GBRAIN, restore)
    assert not list(restore.iterdir())


def test_gbrain_v1_read_and_stage_warns_about_missing_owner_proof(
    brain_points, tmp_path, capsys
):
    point = brain_points / b.create(brain_points, b.GBRAIN, now=DAY)
    manifest = point / "manifest.json"
    data = json.loads(manifest.read_bytes())
    del data["attributes"]
    data["schema"] = 1
    manifest.write_text(json.dumps(data))
    (point / "payload").chmod(0o711)
    assert b.verify(point, b.GBRAIN)["schema"] == 1
    assert "Owners and permissions are unverified" in capsys.readouterr().err
    dest = tmp_path / "restore"
    dest.mkdir()
    staged = b.restore(point, b.GBRAIN, dest)
    assert b.inventory(staged) == data["files"]
    assert "Owners and permissions are unverified" in capsys.readouterr().err


@pytest.mark.parametrize("ignored", [True, False])
def test_gbrain_mixed_owner_recovery_on_generated_storage(
    tmp_path, monkeypatch, ignored
):
    """Model numeric owners without changing host file ownership."""
    from pathlib import Path

    real = Path.lstat
    assigned = {}

    def mapped(path, uid, gid):
        info = real(path)
        assigned[info.st_dev, info.st_ino] = (uid, gid)

    def lstat(path):
        info = real(path)
        values = list(info)
        values[4:6] = assigned.get(
            (info.st_dev, info.st_ino), (info.st_uid, info.st_gid)
        )
        return os.stat_result(values)

    def chown(fd, uid, gid):
        info = os.fstat(fd)
        if not ignored:
            assigned[info.st_dev, info.st_ino] = (uid, gid)

    trees = {k: tmp_path / k for k in ("brain", "state", "caddy")}
    for folder in trees.values():
        folder.mkdir()
    doc = trees["brain"] / "notes.md"
    doc.write_text("synthetic")
    doc.chmod(0o640)
    key = trees["state"] / ".private"
    key.write_text("synthetic")
    key.chmod(0o600)
    mapped(trees["brain"], 99, 100)
    mapped(trees["state"], 99, 100)
    mapped(trees["caddy"], 0, 0)
    mapped(doc, 1250, 2040)
    mapped(key, 99, 100)
    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(b.os, "fchown", chown)
    monkeypatch.setattr(b, "gbrain_trees", lambda: trees)
    monkeypatch.setattr(b, "check_gbrain_cluster", lambda _: None)
    monkeypatch.setattr(b.shutil, "chown", lambda p, **kw: mapped(p, 997, 997))

    def postgres(*args):
        if "-D" in args:
            version = args[args.index("-D") + 1] / "PG_VERSION"
            version.write_text("17")
            mapped(version, 997, 997)

    monkeypatch.setattr(b, "command", postgres)
    base, dest = tmp_path / "backup", tmp_path / "restore"
    base.mkdir()
    dest.mkdir()
    if ignored:
        with pytest.raises(ValueError, match="ownership"):
            b.create(base, b.GBRAIN)
        assert not list(base.iterdir())
        return
    point = base / b.create(base, b.GBRAIN)
    staged = b.restore(point, b.GBRAIN, dest)
    for copy in (point / "payload", staged):
        observed = b.attributes(copy, b.inventory(copy))
        assert (
            observed == json.loads((point / "manifest.json").read_text())["attributes"]
        )
        assert (
            observed["postgres"][:2]
            == observed["postgres/PG_VERSION"][:2]
            == [997, 997]
        )
        assert observed["brain"][:2] == [99, 100] and observed["caddy"][:2] == [0, 0]
        assert observed["brain/notes.md"] == [1250, 2040, 0o640]
        assert observed["state/.private"] == [99, 100, 0o600]


def test_gbrain_never_replaces_same_time_or_external_destination(
    brain_points, tmp_path, monkeypatch
):
    point = brain_points / b.create(brain_points, b.GBRAIN, now=DAY)
    with pytest.raises(ValueError, match="already exists"):
        b.create(brain_points, b.GBRAIN, now=DAY)
    dest = tmp_path / "restore"
    dest.mkdir()

    def command(*args):
        if args[-1].is_relative_to(dest):
            (dest / "extra").touch()

    monkeypatch.setattr(b, "command", command)
    with pytest.raises(ValueError, match="destination changed"):
        b.restore(point, b.GBRAIN, dest)
    assert list(dest.iterdir()) == [dest / "extra"]


def test_gbrain_private_lock_blocks_aliases(tmp_path):
    alias = tmp_path / "other"
    alias.touch(mode=0o600)
    (tmp_path / ".lock").hardlink_to(alias)
    with pytest.raises(ValueError, match="private"), b.locked(tmp_path, private=True):
        pytest.fail("accepted a hard-linked lock")


@pytest.mark.parametrize("key", ["schema", "attributes", "state/.private"])
def test_gbrain_manifest_rejects_duplicate_keys_at_every_level(brain_points, key):
    point = brain_points / b.create(brain_points, b.GBRAIN, now=DAY)
    manifest = point / "manifest.json"
    needle = json.dumps(key) + ":"
    manifest.write_text(
        manifest.read_text().replace(needle, needle + " null, " + needle, 1)
    )
    with pytest.raises(ValueError, match="Duplicate"):
        b.verify(point, b.GBRAIN)


@pytest.mark.parametrize("filename", ["source", "path", "backup-writer.json"])
@pytest.mark.parametrize("fault", ["missing", "empty", "link"])
def test_require_verified_gbrain_writer_files(brain_points, filename, fault):
    path = b.RUN / "gbrain-aio" / filename
    path.unlink()
    if fault == "empty":
        path.touch()
    if fault == "link":
        path.symlink_to("ready")
    with pytest.raises(ValueError, match="not ready"):
        b.create(brain_points, b.GBRAIN, True, DAY)
    assert not list(brain_points.iterdir())


@pytest.mark.parametrize("phase", [1, 2, 3])
@pytest.mark.parametrize("failure", ["lost", "timeout", "replaced"])
def test_writer_is_checked_before_creation_publication_and_expiry(
    brain_points, monkeypatch, phase, failure
):
    monkeypatch.setenv("AIO_BACKUP_DAILY", "1")
    monkeypatch.setenv("AIO_BACKUP_WEEKLY", "1")
    first = b.create(brain_points, b.GBRAIN, True, DAY)
    run = b.subprocess.run
    calls = 0

    def changed(args, **kwargs):
        nonlocal calls
        result = run(args, **kwargs)
        if args[0] == "gosu":
            calls += 1
            if calls == phase:
                if failure == "timeout":
                    raise b.subprocess.TimeoutExpired(args, 40)
                if failure == "lost":
                    return b.subprocess.CompletedProcess(args, 1)
                receipt = b.RUN / "gbrain-aio/backup-writer.json"
                receipt.rename(receipt.with_suffix(".old"))
                receipt.write_text("synthetic")
        return result

    monkeypatch.setattr(b.subprocess, "run", changed)
    with pytest.raises((ValueError, b.subprocess.TimeoutExpired)):
        b.create(brain_points, b.GBRAIN, True, DAY + timedelta(days=8))
    assert calls == phase
    assert first in b.points(brain_points)
    assert len(b.points(brain_points)) == (2 if phase == 3 else 1)
    b.verify(brain_points / first, b.GBRAIN)
    manual = b.create(brain_points, b.GBRAIN, now=DAY)
    b.verify(brain_points / manual, b.GBRAIN)
    assert calls == phase
