"""Local recovery points for stateful Factory containers. Python 3.11+."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ID = re.compile(r"(\d{8}T\d{6}Z)-(manual|scheduled)")
PG = Path("/usr/lib/postgresql/17/bin")
ROOT = Path("/backups")
RESTORE = Path("/restore")


def mount(path):
    return any(
        line.split()[4] == str(path)
        for line in Path("/proc/self/mountinfo").read_text().splitlines()
    )


def stamp(point):
    if not ID.fullmatch(point):
        raise ValueError("Invalid recovery point identifier")
    return datetime.strptime(point[:16], "%Y%m%dT%H%M%SZ").date()


def retention(names, daily=7, weekly=4):
    if not (1 <= daily <= 365 and 1 <= weekly <= 104):
        raise ValueError("Invalid retention settings")
    days, weeks, keep = set(), set(), set()
    for name in sorted(names, reverse=True):
        if not ID.fullmatch(name) or not name.endswith("-scheduled"):
            continue
        day = stamp(name)
        week = day.isocalendar()[:2]
        if day not in days and len(days) < daily:
            keep.add(name)
            days.add(day)
        if week not in weeks and len(weeks) < weekly:
            keep.add(name)
            weeks.add(week)
    return {n for n in names if ID.fullmatch(n) and n.endswith("-scheduled")} - keep


def inventory(root, *, live_service=False):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Missing or linked data directory")
    result = {}
    # Refuse to follow links or special files from user-mapped directories.
    for directory, dirs, files in os.walk(root, onerror=raise_error):
        for name in sorted(dirs + files):
            path = Path(directory) / name
            info = path.lstat()
            key = path.relative_to(root).as_posix()
            if live_service and stat.S_ISSOCK(info.st_mode):
                continue
            if stat.S_ISDIR(info.st_mode):
                result[key] = "dir"
            elif stat.S_ISREG(info.st_mode):
                with path.open("rb") as stream:
                    result[key] = hashlib.file_digest(stream, "sha256").hexdigest()
            else:
                raise ValueError(
                    "Linked or special file found. Preserve it separately and review storage."
                )
    return result


def raise_error(exc):
    raise exc


def service_sockets(directory, names):
    # Unix sockets are endpoints owned by a live process. Never follow links.
    return {
        name
        for name in names
        if stat.S_ISSOCK((Path(directory) / name).lstat().st_mode)
    }


def checked_copy(old, new, *, live_service=False):
    # A host can bind the backup volume a second time below application data.
    # Never recursively include the current staging directory.
    for directory, _, _ in os.walk(old, onerror=raise_error):
        if new.parent.samefile(directory):
            raise ValueError("Source and destination mounts overlap")
    before = inventory(old, live_service=live_service)
    shutil.copytree(
        old, new, symlinks=True, ignore=service_sockets if live_service else None
    )
    if before != inventory(new) or before != inventory(old, live_service=live_service):
        raise ValueError("Files changed during copy. Quiesce writers and retry.")


def command(*args):
    subprocess.run(
        args,
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        timeout=7200,
    )


def verify(point, app):
    stamp(point.name)
    metadata = point / "manifest.json"
    if point.is_symlink() or metadata.is_symlink():
        raise ValueError("Invalid recovery point")
    data = json.loads(metadata.read_text())
    payload = point / "payload"
    if (
        data.get("schema") != 1
        or data.get("app") != app
        or data.get("id") != point.name
    ):
        raise ValueError("Recovery point identity mismatch")
    if data.get("files") != inventory(payload):
        raise ValueError("Recovery point failed checksum verification")
    if (payload / "postgres/PG_VERSION").read_text().strip() != "17":
        raise ValueError("Incompatible PostgreSQL major")
    parts = (
        {"postgres", "state", "redis"}
        if app == "honcho-aio"
        else {"postgres", "state", "brain", "caddy"}
    )
    if {p.name for p in payload.iterdir()} != parts:
        raise ValueError("Missing recovery component")
    if app == "honcho-aio":
        command("redis-check-rdb", payload / "redis/dump.rdb")
    command(PG / "pg_verifybackup", payload / "postgres")
    return data


def snapshot(root, app):
    cluster = root / "postgres"
    cluster.mkdir(mode=0o700)
    shutil.chown(cluster, user="postgres", group="postgres")
    command(
        "gosu",
        "postgres",
        PG / "pg_basebackup",
        "-h",
        "/run/postgresql",
        "-U",
        "postgres",
        "-D",
        cluster,
        "-X",
        "stream",
        "--no-password",
        "--checkpoint=fast",
    )
    command(PG / "pg_verifybackup", cluster)
    if app == "honcho-aio":
        checked_copy(Path("/var/lib/honcho"), root / "state")
        (root / "redis").mkdir()
        command("redis-cli", "--rdb", root / "redis/dump.rdb")
        command("redis-check-rdb", root / "redis/dump.rdb")
    else:
        base = os.environ.get("AIO_APPDATA", "")
        if not base and Path("/data/aio/data/postgres/PG_VERSION").exists():
            base = "/data/aio"
        home = Path(base) / "gbrain-home" if base else Path("/var/lib/gbrain")
        caddy = Path(base) / "caddy" if base else Path("/config/caddy")
        brain = Path("/source/brain") if mount("/source/brain") else Path("/my-brain")
        if not mount(brain):
            raise ValueError("No persistent brain mount detected")
        for src, dst in [(home, "state"), (caddy, "caddy"), (brain, "brain")]:
            checked_copy(src, root / dst, live_service=dst in {"state", "caddy"})


def points(base):
    return sorted(
        p.name
        for p in base.iterdir()
        if ID.fullmatch(p.name)
        and p.is_dir()
        and not p.is_symlink()
        and (p / "manifest.json").is_file()
    )


def create(base, app, scheduled=False, now=None):
    now = now or datetime.now(timezone.utc)
    name = now.strftime("%Y%m%dT%H%M%SZ") + ("-scheduled" if scheduled else "-manual")
    if (base / name).exists() or (base / name).is_symlink():
        raise ValueError("Recovery point already exists")
    with tempfile.TemporaryDirectory(prefix=".creating-", dir=base) as work:
        tmp = Path(work)
        tmp.chmod(0o711)
        point = tmp / name
        point.mkdir(mode=0o711)
        payload = point / "payload"
        payload.mkdir(mode=0o711)
        point.chmod(0o711)
        payload.chmod(0o711)
        snapshot(payload, app)
        point.chmod(0o700)
        data = {"schema": 1, "app": app, "id": name, "files": inventory(payload)}
        (point / "manifest.json").write_text(json.dumps(data, sort_keys=True))
        verify(point, app)
        point.rename(base / name)
    if scheduled:
        expired = retention(
            points(base),
            int(os.getenv("AIO_BACKUP_DAILY", "7")),
            int(os.getenv("AIO_BACKUP_WEEKLY", "4")),
        )
        for old in sorted(expired):
            if old >= name:
                raise ValueError("Unexpected backup clock. Refusing rotation.")
            verify(base / old, app)
            shutil.rmtree(base / old)
    return name


def restore(point, app, destination):
    # Recover into a *new* directory. The running database is never a target.
    if destination.is_symlink() or any(destination.iterdir()):
        raise ValueError("Choose an empty separate restore directory")
    proof = verify(point, app)
    target = destination / point.name
    if target.exists() or target.is_symlink():
        raise ValueError("Restore target already exists")
    with tempfile.TemporaryDirectory(prefix=".restoring-", dir=destination) as work:
        tmp = Path(work) / "instance"
        checked_copy(point / "payload", tmp)
        tmp.chmod(0o700)
        if inventory(tmp) != proof["files"]:
            raise ValueError("Restore does not match verified manifest")
        command(PG / "pg_verifybackup", tmp / "postgres")
        tmp.rename(target)
    return target


@contextmanager
def locked(base):
    fd = os.open(base / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", choices=("gbrain-aio", "honcho-aio"))
    parser.add_argument(
        "operation", choices=("create", "list", "verify", "restore", "schedule")
    )
    parser.add_argument("point", nargs="?")
    args = parser.parse_args()
    schedule = args.operation == "schedule"
    if schedule and os.getenv("AIO_BACKUP_ENABLED", "false") != "true":
        while True:
            time.sleep(86400)
    if not mount(ROOT):
        raise ValueError("Map a dedicated persistent /backups directory first")
    base = ROOT / args.app
    if base.is_symlink():
        raise ValueError("Invalid backup directory")
    base.mkdir(mode=0o711, exist_ok=True)
    # Let gosu postgres traverse only to its empty staging directory.
    if args.operation in {"create", "schedule"}:
        base.chmod(0o711)
    while True:
        with locked(base):
            if args.operation == "list":
                print(*points(base), sep="\n")
            elif args.operation == "create":
                print(create(base, args.app))
            elif schedule:
                now = datetime.now(timezone.utc)
                if now.hour >= 2 and not any(
                    n.startswith(now.strftime("%Y%m%d")) and n.endswith("-scheduled")
                    for n in points(base)
                ):
                    print(create(base, args.app, True, now), flush=True)
            else:
                if not args.point:
                    parser.error("A recovery point identifier is required")
                stamp(args.point)
                point = base / args.point
                if args.operation == "verify":
                    verify(point, args.app)
                    print("Verified", point.name)
                else:
                    if not mount(RESTORE) or ROOT.samefile(RESTORE):
                        raise ValueError("Map a separate /restore location")
                    print(restore(point, args.app, RESTORE))
        if not schedule:
            break
        time.sleep(3600)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print("Backup failed:", exc, file=sys.stderr)
        raise SystemExit(1)
