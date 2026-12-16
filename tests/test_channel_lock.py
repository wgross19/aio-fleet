import errno
import fcntl
import os
import select
import subprocess
import sys
from pathlib import Path

import pytest

from aio_fleet.channel_lock import channel_lock
from aio_fleet.promotion import Hold
from aio_fleet.publisher_policy import APPS


@pytest.fixture
def root(tmp_path):
    directory = tmp_path.resolve() / "locks"
    directory.mkdir(mode=0o700)
    return directory


def test_app_is_the_only_lock_key(root):
    with channel_lock(root, APPS[0]) as first:
        assert first()
        with pytest.raises(Hold), channel_lock(root, APPS[0]):
            pytest.fail("second writer entered")
        with channel_lock(root, APPS[1]) as second:
            assert first() and second()
        assert first() and not second()
    inode = (root / (APPS[0] + ".lock")).stat().st_ino
    with channel_lock(root, APPS[0]) as retry:
        assert not first() and retry()
        assert (root / (APPS[0] + ".lock")).stat().st_ino == inode


def test_fork_contention_and_abrupt_exit(root):
    # Fork inside a clean single-threaded interpreter. The child cannot use
    # the guard, and closing its copy must not release the parent's lock.
    script = """
import os, sys
sys.path.insert(0, sys.argv[1])
from aio_fleet.channel_lock import channel_lock
with channel_lock(sys.argv[2], sys.argv[3]) as guard:
    pid = os.fork()
    if pid == 0:
        os._exit(1 if guard() else 0)
    if os.waitpid(pid, 0)[1] != 0 or not guard():
        raise RuntimeError("bad fork state")
    print("held", flush=True)
    sys.stdin.read()
"""
    cmd = [sys.executable, "-I", "-c", script, Path("src").resolve(), root, APPS[0]]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as writer:
        try:
            assert select.select([writer.stdout], [], [], 10)[0]
            assert writer.stdout.readline() == b"held\n"
            path = root / (APPS[0] + ".lock")
            os.utime(path, (1, 1))
            with pytest.raises(Hold), channel_lock(root, APPS[0]):
                pytest.fail("old timestamp must not allow stealing a lock")
        finally:
            writer.kill()
            writer.wait(timeout=10)
    with channel_lock(root, APPS[0]) as recovered:
        assert recovered()


def test_fail_closed_when_kernel_lock_is_unavailable(root, monkeypatch):
    def unsupported(*args):
        raise OSError(errno.ENOSYS, "unsupported")

    with monkeypatch.context() as patch:
        patch.setattr(fcntl, "flock", unsupported)
        with pytest.raises(Hold), channel_lock(root, APPS[0]):
            pytest.fail("no fallback to a timestamp lock")
    with pytest.raises(OSError, match="interrupted"), channel_lock(root, APPS[0]):
        raise OSError("interrupted")
    with channel_lock(root, APPS[0]) as guard:
        assert guard()


@pytest.mark.parametrize("app", [None, [], "../bad", APPS[0] + "/latest", "other"])
def test_unenrolled_key(root, app):
    with pytest.raises(Hold), channel_lock(root, app):
        pytest.fail("unexpected app")
    assert not list(root.iterdir())


def test_reject_untrusted_roots(root):
    alias = root.parent / "alias"
    alias.symlink_to(root, target_is_directory=True)
    child = root / "child"
    child.mkdir(mode=0o700)
    for bad in (
        "relative",
        root / ".." / root.name,
        root / "missing",
        alias,
        alias / "child",
    ):
        with pytest.raises(Hold), channel_lock(bad, APPS[0]):
            pytest.fail("unsafe directory")
    root.chmod(0o777)
    for bad in (root, child):
        with pytest.raises(Hold), channel_lock(bad, APPS[0]):
            pytest.fail("unsafe permissions")


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "open", "directory"])
def test_unsafe_existing_lock(root, kind):
    entry = root / (APPS[0] + ".lock")
    target = root / "untouched"
    target.write_bytes(b"unchanged")
    target.chmod(0o600)
    if kind == "symlink":
        entry.symlink_to(target)
    elif kind == "hardlink":
        entry.hardlink_to(target)
    elif kind == "fifo":
        os.mkfifo(entry, 0o600)
    elif kind == "directory":
        entry.mkdir()
    else:
        entry.touch()
        entry.chmod(0o644)
    with pytest.raises(Hold), channel_lock(root, APPS[0]):
        pytest.fail("unexpected lock file")
    assert target.read_bytes() == b"unchanged"


@pytest.mark.parametrize("change", ["unlink", "replace", "move_root", "mode"])
def test_guard_revalidates_directory_and_file(root, change):
    with pytest.raises(Hold, match="changed"), channel_lock(root, APPS[0]) as guard:
        path = root / (APPS[0] + ".lock")
        if change == "move_root":
            root.rename(root.with_name("moved"))
            root.mkdir(mode=0o700)
        elif change == "mode":
            root.chmod(0o755)
        else:
            path.unlink()
            if change == "replace":
                path.touch(mode=0o600)
        assert not guard()
    assert not guard()
