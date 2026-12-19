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
from datetime import UTC, datetime
from pathlib import Path

ID = re.compile(r"(\d{8}T\d{6}Z)-(manual|scheduled)")
PG = Path("/usr/lib/postgresql/17/bin")
ROOT = Path("/backups")
RESTORE = Path("/restore")
GBRAIN = "gbrain-aio"
RUN = Path("/run")
LOCAL_PG = (
    "gosu",
    "postgres",
    "/usr/bin/env",
    "-i",
    "PATH=/usr/bin:/bin",
    "HOME=/var/lib/postgresql",
    "LANG=C",
)
SOCKET = ("-h", "/run/postgresql", "-p", "5432", "-U", "postgres")


def mount(path):
    return any(
        line.split()[4] == str(path)
        for line in Path("/proc/self/mountinfo").read_text().splitlines()
    )


def separate_gbrain_storage(info, operation):
    """Reject aliases visible inside the container before writing even a lock."""
    rows = []
    for line in info.splitlines():
        fields = line.split()
        if (
            len(fields) < 10
            or not fields[3].startswith("/")
            or not fields[4].startswith("/")
        ):
            raise ValueError("Unrecognized mount information")
        # Linux escapes whitespace and backslashes in both mountinfo path fields.
        # Compare the encoded components without interpreting host text as paths.
        path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
        rows.append((Path(path), fields[2], Path(fields[3]), fields[5].split(",")))
    protected = {
        Path(p)
        for p in (
            "/data/aio",
            "/data/postgres",
            "/var/lib/gbrain",
            "/config/caddy",
            "/source/brain",
            "/my-brain",
            "/session-logs",
        )
    }
    explicit = os.getenv("AIO_APPDATA")
    if explicit:
        protected.add(Path(explicit))
    for destination in (ROOT, RESTORE):
        selected = [r for r in rows if r[0] == destination]
        if not selected and destination == RESTORE and operation != "restore":
            continue
        if len(selected) != 1 or destination.is_symlink() or not destination.is_dir():
            raise ValueError("Expected separate backup and recovery mounts")
        _, device, root, flags = selected[0]
        # The backup root also supplies the exclusive lock for readers.
        if "rw" not in flags and (destination == ROOT or operation == "restore"):
            raise ValueError("Recovery storage requires a writable mount")
        if any(
            destination.is_relative_to(p) or p.is_relative_to(destination)
            for p in protected
        ):
            raise ValueError("Recovery storage overlaps application paths")
        for path, other_device, other_root, _ in rows:
            if path == destination:
                continue
            if path.is_relative_to(destination):
                raise ValueError("Nested recovery mounts are unsafe")
            if path not in (ROOT, RESTORE) and not any(
                path.is_relative_to(p) for p in protected
            ):
                continue
            if destination.samefile(path) or (
                device == other_device
                and (root.is_relative_to(other_root) or other_root.is_relative_to(root))
            ):
                raise ValueError("Recovery storage overlaps a live or backup mount")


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


def attributes(root, files, *, live_git=False):
    """Only inspect paths discovered by our own no-link inventory."""
    result = {}
    for key in (".", *files):
        path = root / key
        info = path.lstat()
        mode = stat.S_IMODE(info.st_mode)
        directory = stat.S_ISDIR(info.st_mode)
        # Directory setgid and sticky bits have legitimate sharing semantics.
        # Never recreate set-ID programs or file capabilities under root.
        if (
            directory != (key == "." or files[key] == "dir")
            or not (directory or stat.S_ISREG(info.st_mode))
            or mode & stat.S_ISUID
            or (not directory and mode & (stat.S_ISGID | stat.S_ISVTX))
            or (
                not directory
                and info.st_nlink != 1
                and not (live_git and key.startswith(".git/objects/"))
            )
            or (
                hasattr(os, "listxattr")
                and "security.capability" in os.listxattr(path, follow_symlinks=False)
            )
            or not (0 <= info.st_uid < 4294967295 and 0 <= info.st_gid < 4294967295)
        ):
            raise ValueError("Unsafe ownership, links or permissions in GBrain storage")
        result[key] = [info.st_uid, info.st_gid, mode]
    return result


def preserve_attributes(target, observed):
    # Newly created, private staging trees only. Never use manifest values or
    # caller-provided paths to change permissions. Set parents last.
    for key in sorted(observed, key=lambda k: len(Path(k).parts), reverse=True):
        path = target / key
        entry = path.lstat()
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(fd)
            if not os.path.samestat(entry, before) or not (
                stat.S_ISDIR(before.st_mode)
                or (stat.S_ISREG(before.st_mode) and before.st_nlink == 1)
            ):
                raise ValueError("Unsafe file during GBrain staging")
            uid, gid, mode = observed[key]
            if (before.st_uid, before.st_gid) != (uid, gid):
                os.fchown(fd, uid, gid)
            # chown may clear inherited setgid. Restore the reviewed mode last.
            if stat.S_IMODE(os.fstat(fd).st_mode) != mode:
                os.fchmod(fd, mode)
        finally:
            os.close(fd)


def checked_copy(old, new, *, live_service=False, expected=None, live_git=False):
    # A host can bind the backup volume a second time below application data.
    # Never recursively include the current staging directory.
    for directory, _, _ in os.walk(old, onerror=raise_error):
        if new.parent.samefile(directory):
            raise ValueError("Source and destination mounts overlap")
    before = inventory(old, live_service=live_service)
    if expected is not None:
        observed = attributes(old, before, live_git=live_git)
        if (before, observed) != expected:
            raise ValueError("Files changed during backup. Quiesce writers and retry.")
    shutil.copytree(
        old, new, symlinks=True, ignore=service_sockets if live_service else None
    )
    if before != inventory(new) or before != inventory(old, live_service=live_service):
        raise ValueError("Files changed during copy. Quiesce writers and retry.")
    if expected is not None:
        preserve_attributes(new, observed)
        if observed != attributes(new, before) or observed != attributes(
            old, before, live_git=live_git
        ):
            raise ValueError("GBrain ownership or permissions changed during copy")


def command(*args):
    subprocess.run(
        args,
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        timeout=7200,
    )


def unique_fields(pairs):
    value = {}
    for name, item in pairs:
        if name in value:
            raise ValueError("Duplicate GBrain manifest field")
        value[name] = item
    return value


def verify(point, app):
    stamp(point.name)
    metadata = point / "manifest.json"
    if point.is_symlink() or metadata.is_symlink():
        raise ValueError("Invalid recovery point")
    if app == GBRAIN and (not metadata.is_file() or metadata.stat().st_nlink != 1):
        raise ValueError("Expected an unlinked regular recovery manifest")
    data = json.loads(
        metadata.read_text(), object_pairs_hook=unique_fields if app == GBRAIN else None
    )
    payload = point / "payload"
    if app == GBRAIN:
        if not isinstance(data, dict) or type(data.get("schema")) is not int:
            raise ValueError("Invalid GBrain manifest")
        fields = {"schema", "id", "app", "files"}
        if data["schema"] == 2:
            fields.add("attributes")
        if data["schema"] not in (1, 2) or set(data) != fields:
            raise ValueError("Invalid GBrain manifest")
    if (
        (app != GBRAIN and data.get("schema") != 1)
        or data.get("app") != app
        or data.get("id") != point.name
    ):
        raise ValueError("Recovery point identity mismatch")
    files = inventory(payload)
    if data.get("files") != files:
        raise ValueError("Recovery point failed checksum verification")
    if app == GBRAIN:
        actual = attributes(payload, files)
        if data["schema"] == 1:
            print(
                "Legacy GBrain backup. Owners and permissions are unverified. "
                "Check the original numeric IDs and modes before starting a restored copy.",
                file=sys.stderr,
            )
        elif (
            data.get("attributes") != actual
            or any(
                type(n) is not int
                for values in data["attributes"].values()
                for n in values
            )
            or actual["."][2] != 0o700
            or actual["."][0] != os.geteuid()
            or point.stat().st_uid != os.geteuid()
            or metadata.stat().st_uid != os.geteuid()
            or stat.S_IMODE(point.stat().st_mode) != 0o700
            or stat.S_IMODE(metadata.stat().st_mode) != 0o600
        ):
            raise ValueError("GBrain ownership or permissions differ from the manifest")
    if (payload / "postgres/PG_VERSION").read_text().strip() != "17":
        raise ValueError("Incompatible PostgreSQL major")
    parts = (
        {"postgres", "state", "redis"}
        if app == "honcho-aio"
        else {"postgres", "state", "brain", "caddy"}
    )
    if {p.name for p in payload.iterdir()} != parts:
        raise ValueError("Missing recovery component")
    if app == GBRAIN and not all((payload / part).is_dir() for part in parts):
        raise ValueError("Invalid GBrain recovery component")
    if app == "honcho-aio":
        command("redis-check-rdb", payload / "redis/dump.rdb")
    command(PG / "pg_verifybackup", payload / "postgres")
    return data


def gbrain_trees():
    base = os.environ.get("AIO_APPDATA", "")
    if not base and Path("/data/aio/data/postgres/PG_VERSION").exists():
        base = "/data/aio"
    home = Path(base) / "gbrain-home" if base else Path("/var/lib/gbrain")
    caddy = Path(base) / "caddy" if base else Path("/config/caddy")
    brain = [Path(p) for p in ("/source/brain", "/my-brain") if mount(p)]
    if len(brain) != 1:
        raise ValueError("Expected exactly one persistent brain mount")
    return {"state": home, "caddy": caddy, "brain": brain[0]}


def check_gbrain_cluster(home):
    """Plain pg_basebackup must never write to an external tablespace."""
    data = (
        Path("/data/postgres")
        if home == Path("/var/lib/gbrain")
        else home.parent / "data/postgres"
    )
    tablespaces = data / "pg_tblspc"
    if (
        data.resolve() != data
        or any(p.is_symlink() or not p.is_dir() for p in (tablespaces, data / "pg_wal"))
        or any(tablespaces.iterdir())
    ):
        raise ValueError(
            "Linked storage or external PostgreSQL tablespaces are unsupported"
        )
    result = subprocess.run(
        [
            *LOCAL_PG,
            PG / "psql",
            *SOCKET,
            "-XAtqw",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            (
                "SELECT current_setting('data_directory'), count(*) FROM pg_tablespace "
                "WHERE spcname NOT IN ('pg_default','pg_global')"
            ),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    if result.stdout.strip() != f"{data}|0":
        raise ValueError("Unexpected PostgreSQL cluster or external tablespaces")


def snapshot(root, app):
    # Bracket the PostgreSQL snapshot and all service-file copies. This detects
    # sustained changes across trees, but still requires a quiet writer window.
    trees = gbrain_trees() if app == GBRAIN else {}

    def capture(key, src):
        files = inventory(src, live_service=key != "brain")
        return files, attributes(src, files, live_git=key == "brain")

    before = {key: capture(key, src) for key, src in trees.items()}
    if app == GBRAIN:
        check_gbrain_cluster(trees["state"])
    cluster = root / "postgres"
    cluster.mkdir(mode=0o700)
    shutil.chown(cluster, user="postgres", group="postgres")
    command(
        *(LOCAL_PG if app == GBRAIN else ("gosu", "postgres")),
        PG / "pg_basebackup",
        *(SOCKET if app == GBRAIN else ("-h", "/run/postgresql", "-U", "postgres")),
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
        # Only pg_basebackup needs traversal. Seal the payload before writing
        # any data carrying application or document permissions.
        root.chmod(0o700)
        check_gbrain_cluster(trees["state"])
        for key, src in trees.items():
            checked_copy(
                src,
                root / key,
                live_service=key != "brain",
                expected=before[key],
                live_git=key == "brain",
            )
        for key, src in trees.items():
            if before[key] != capture(key, src):
                raise ValueError(
                    "Files changed during backup. Quiesce writers and retry."
                )


def points(base):
    return sorted(
        p.name
        for p in base.iterdir()
        if ID.fullmatch(p.name)
        and p.is_dir()
        and not p.is_symlink()
        and (p / "manifest.json").is_file()
    )


def gbrain_limits():
    values = os.getenv("AIO_BACKUP_DAILY") or "7", os.getenv("AIO_BACKUP_WEEKLY") or "4"
    try:
        limits = tuple(map(int, values))
    except ValueError:
        raise ValueError("Invalid retention settings") from None
    retention([], *limits)
    return limits


def gbrain_schedule(base, name):
    prior = sorted(
        p.name
        for p in base.iterdir()
        if ID.fullmatch(p.name) and p.name.endswith("-scheduled")
    )
    if prior and prior[-1] >= name:
        raise ValueError("Unexpected backup clock. Refusing rotation.")
    expired = sorted(retention([*prior, name], *gbrain_limits()))
    return prior, expired


def gbrain_readiness():
    """Identify one uninterrupted, healthy boot before scheduled operations."""
    runtime = RUN / "gbrain-aio"
    trees = gbrain_trees()
    state = trees["state"] / ".gbrain"
    certs = trees["caddy"] / "certs"
    reason = (
        "GBrain is not ready for scheduled backups. Check startup and source recovery."
    )

    def markers():
        if (
            any(
                p.is_symlink() or not p.is_dir()
                for p in (runtime, state, state / "persistence", certs, *trees.values())
            )
            or os.path.lexists(runtime / "awaiting-import")
            or any(
                os.path.lexists(state / name)
                for name in (
                    "need-first-sync",
                    "need-graph-backfill",
                    "need-first-doctor",
                    "aio-migration.json",
                )
            )
        ):
            raise ValueError(reason)
        receipt = []
        # Caddy or GBrain may still be serving a cached configuration after
        # a required file has gone missing. Never rotate on that evidence.
        empty = (RUN / "gbrain-aio-clients-ready", runtime / "verified")
        required = (
            runtime / "ready",
            runtime / "source",
            runtime / "path",
            runtime / "backup-writer.json",
            trees["state"] / "runtime.env",
            state / "persistence/host.json",
            state / "config.json",
            state / "persistence/source-parent-reservation.json",
            trees["brain"] / ".gbrain-owner.json",
            certs / "ca.pem",
            certs / "cert.pem",
            certs / "key.pem",
        )
        for path in (*empty, *required):
            if not os.path.lexists(path):
                raise ValueError(reason)
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or (info.st_size == 0) != (path in empty)
            ):
                raise ValueError(reason)
            receipt.append(
                (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns)
            )
        return tuple(receipt)

    before = markers()
    # Stale files alone cannot prove the services survived. Use only the
    # bundled HTTPS listener and its private CA, without redirects or proxies.
    result = subprocess.run(
        [
            "/usr/bin/curl",
            "-q",
            "--noproxy",
            "*",
            "-sS",
            "--max-time",
            "4",
            "--cacert",
            certs / "ca.pem",
            "-o",
            "/dev/null",
            "-w",
            "%{http_code}",
            "https://127.0.0.1:3132/health",
        ],
        env={"PATH": "/usr/bin:/bin"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=6,
    )
    if result.returncode or result.stdout != b"200" or markers() != before:
        raise ValueError(reason)
    # A healthy API can outlive a lost writer, an administrative lock or
    # a replaced reservation. Compare against this boot's native identity
    # without starting setup or invoking a CLI that can edit Git metadata.
    check = subprocess.run(
        ["gosu", "gbrain", "/usr/local/bin/gbrain-backup-ready"],
        env={"PATH": "/usr/local/bin:/usr/sbin:/usr/bin:/bin"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=40,
    )
    if check.returncode or markers() != before:
        raise ValueError(reason)
    return before


def create(base, app, scheduled=False, now=None):
    now = now or datetime.now(UTC)
    name = now.strftime("%Y%m%dT%H%M%SZ") + ("-scheduled" if scheduled else "-manual")
    if (base / name).exists() or (base / name).is_symlink():
        raise ValueError("Recovery point already exists")
    if app == GBRAIN and scheduled:
        # A future point must never displace a known good backup.
        prior, expired = gbrain_schedule(base, name)
        ready = gbrain_readiness()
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
        if app == GBRAIN:
            payload.chmod(0o700)
            data.update(schema=2, attributes=attributes(payload, data["files"]))
        (point / "manifest.json").write_text(json.dumps(data, sort_keys=True))
        if app == GBRAIN:
            (point / "manifest.json").chmod(0o600)
        verify(point, app)
        if app == GBRAIN and scheduled and gbrain_readiness() != ready:
            raise ValueError(
                "GBrain restarted during backup. Refusing scheduled point."
            )
        if app == GBRAIN and os.path.lexists(base / name):
            raise ValueError("Recovery point already exists")
        point.rename(base / name)
    if app == GBRAIN and scheduled:
        if [n for n in points(base) if n.endswith("-scheduled")] != [*prior, name]:
            raise ValueError("Scheduled backup set changed. Refusing rotation.")
        # Never count a damaged retained point toward the user's recovery
        # window. Recheck all scheduled predecessors before the first deletion.
        if expired:
            for old in prior:
                verify(base / old, app)
        for old in expired:
            point = base / old
            if {item.name for item in point.iterdir()} != {"manifest.json", "payload"}:
                raise ValueError("Unrecognized files. Refusing rotation.")
        for old in expired:
            if gbrain_readiness() != ready:
                raise ValueError("GBrain restarted. Refusing further backup rotation.")
            shutil.rmtree(base / old)
    elif scheduled:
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
        if app == GBRAIN and proof["schema"] == 2:
            checked_copy(
                point / "payload", tmp, expected=(proof["files"], proof["attributes"])
            )
        else:
            checked_copy(point / "payload", tmp)
        tmp.chmod(0o700)
        files = inventory(tmp)
        if files != proof["files"]:
            raise ValueError("Restore does not match verified manifest")
        command(PG / "pg_verifybackup", tmp / "postgres")
        if (
            app == GBRAIN
            and proof["schema"] == 2
            and attributes(tmp, files) != proof["attributes"]
        ):
            raise ValueError("Staged GBrain ownership or permissions changed")
        if app == GBRAIN and list(destination.iterdir()) != [Path(work)]:
            raise ValueError("Restore destination changed during staging")
        tmp.rename(target)
    return target


@contextmanager
def locked(base, *, private=False):
    fd = os.open(base / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if private:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise ValueError("Expected a private GBrain backup lock")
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
    if args.app == GBRAIN:
        separate_gbrain_storage(
            Path("/proc/self/mountinfo").read_text(), args.operation
        )
        if schedule:
            gbrain_limits()
    base = ROOT / args.app
    if base.is_symlink():
        raise ValueError("Invalid backup directory")
    if args.app == GBRAIN:
        if not base.exists():
            if args.operation == "list":
                return
            if args.operation not in {"create", "schedule"}:
                raise ValueError("Missing GBrain backup directory")
            base.mkdir(mode=0o711)
            # Only grant traversal on a new, helper-owned staging root.
            base.chmod(0o711)
    else:
        base.mkdir(mode=0o711, exist_ok=True)
        # Let gosu postgres traverse only to its empty staging directory.
        if args.operation in {"create", "schedule"}:
            base.chmod(0o711)
    while True:
        with locked(base, private=args.app == GBRAIN):
            if args.operation == "list":
                print(*points(base), sep="\n")
            elif args.operation == "create":
                print(create(base, args.app))
            elif schedule:
                now = datetime.now(UTC)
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
