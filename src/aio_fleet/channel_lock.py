"""Cooperative POSIX writer exclusion for the entire release of one app.

All writers must use the same trusted, pre-provisioned 0700 directory, UID
and filesystem with working cross-writer flock semantics. Keep its directory
and lock files in place, including after a crash. Never use job-local roots
to coordinate separate runners. This cannot fence other registry clients,
partitioned hosts or detached copy processes. Supervise the whole process
group and reconcile actual destination state before retrying.

Hold the context across ledger reads, both destinations, *all* tags, final
verification and checkpoints. Combine its guard with the evidence checks.
"""

import fcntl
import os
import stat
import threading
from contextlib import contextmanager
from pathlib import Path

from aio_fleet.promotion import Hold
from aio_fleet.publisher_policy import APPS

# flock follows the open file description. A forked Python worker must
# neither keep its parent's lock alive nor issue LOCK_UN on the shared fd.
_mutex = threading.Lock()
_held = set()


def _after_fork():
    try:
        while _held:
            os.close(_held.pop())
    finally:
        _mutex.release()


os.register_at_fork(
    before=_mutex.acquire, after_in_parent=_mutex.release, after_in_child=_after_fork
)


@contextmanager
def _directory(root):
    # Pin each component rather than resolving symlinks or following them
    # between a path check and open. Sticky temporary parents protect a
    # private, worker-owned subtree from other users renaming it.
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_RDONLY
    fd = os.open("/", flags)
    try:
        for component in root.parts[1:]:
            parent = os.fstat(fd)
            if parent.st_uid not in (0, os.geteuid()) or (
                parent.st_mode & 0o022 and not parent.st_mode & stat.S_ISVTX
            ):
                raise Hold("Untrusted channel lock ancestor")
            old, fd = fd, os.open(component, flags, dir_fd=fd)
            os.close(old)
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise Hold("Require a private channel lock directory")
        yield fd
    finally:
        os.close(fd)


def _private(info):
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_nlink == 1
    )


def _acquire(root, name):
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    with _directory(root) as directory, _mutex:
        fd = os.open(name, flags, 0o600, dir_fd=directory)
        try:
            if not _private(os.fstat(fd)):
                raise Hold("Unsafe channel lock file")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _held.add(fd)
            return fd
        except BaseException:
            os.close(fd)
            raise


@contextmanager
def channel_lock(root, app):
    """Yield a live guard, or raise Hold immediately on contention or error."""
    if type(app) is not str or app not in APPS:
        raise Hold("Unenrolled channel")
    name = app + ".lock"
    owner = os.getpid()
    try:
        path = Path(root)
        if path.anchor != "/" or len(path.parts) < 2 or ".." in path.parts:
            raise Hold("Invalid channel lock root")
        fd = _acquire(path, name)
    except (OSError, TypeError, ValueError) as exc:
        raise Hold("Channel lock busy or unavailable") from exc

    active = True

    def guard():
        if not active or os.getpid() != owner:
            return False
        try:
            with _directory(path) as directory:
                entry = os.stat(name, dir_fd=directory, follow_symlinks=False)
                return _private(entry) and os.path.samestat(entry, os.fstat(fd))
        except (OSError, Hold):
            return False

    try:
        if not guard():
            raise Hold("Channel lock unavailable")
        yield guard
        if not guard():
            raise Hold("Channel lock changed")
    finally:
        active = False
        if os.getpid() == owner:
            with _mutex:
                _held.remove(fd)
                os.close(fd)
