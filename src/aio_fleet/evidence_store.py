"""Local POSIX evidence escrow. No signing, qualification or release authority.

Use a private, trusted filesystem with atomic hard links and directory fsync.
Only the API is append-only. Keep independently trusted pins and separate backups.
Interrupted writes can leave hidden staging files, which readers never use.
"""

import hashlib
import io
import json
import os
import re
import secrets
import stat
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path

from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST

BLOCK = 1024 * 1024
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
DIRECTORY = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW


def _pin(digest, size):
    if (
        not isinstance(digest, str)
        or not DIGEST.fullmatch(digest)
        or type(size) is not int
        or not 0 < size <= 2**63 - 1
    ):
        raise Hold("Invalid evidence digest or size")
    return digest[7:]


def _digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _canonical(document):
    try:
        data = json.dumps(
            document, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
        if not isinstance(document, dict) or json.loads(data) != document:
            raise Hold("Require a JSON object with string keys")
        return data
    except (ValueError, TypeError, RecursionError) as exc:
        raise Hold("Invalid evidence document") from exc


def _binding(name, digest, size):
    _pin(digest, size)
    payload = {"name": name, "digest": digest, "size": size}
    return _canonical({**payload, "checksum": _digest(_canonical(payload))})


def _reader(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Hold("Expected regular evidence file")
    return os.fdopen(fd, "rb")


def _verified(directory, name, digest, size):
    with ExitStack() as cleanup:
        stream = cleanup.enter_context(_reader(directory, name))
        if os.fstat(stream.fileno()).st_size != size:
            raise Hold("Evidence size mismatch")
        if "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise Hold("Evidence checksum mismatch")
        stream.seek(0)
        cleanup.pop_all()
        return stream


def _publish(directory, name, stream, digest, size):
    stage = ".incoming-" + secrets.token_hex(16)
    fd = os.open(
        stage,
        os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
        0o600,
        dir_fd=directory,
    )
    try:
        with os.fdopen(fd, "wb") as out:
            checksum = hashlib.sha256()
            remaining = size
            while remaining:
                data = stream.read(min(BLOCK, remaining))
                if not isinstance(data, bytes) or not 0 < len(data) <= remaining:
                    raise Hold("Evidence stream size mismatch")
                out.write(data)
                checksum.update(data)
                remaining -= len(data)
            if stream.read(1) != b"" or "sha256:" + checksum.hexdigest() != digest:
                raise Hold("Evidence stream exceeds size or differs from pin")
            out.flush()
            os.fchmod(fd, 0o400)
            os.fsync(fd)
        # A concurrent winner is valid only if its bytes match our pins.
        try:
            os.link(
                stage,
                name,
                src_dir_fd=directory,
                dst_dir_fd=directory,
                follow_symlinks=False,
            )
        except FileExistsError:
            pass
        with _verified(directory, name, digest, size):
            pass
    finally:
        os.unlink(stage, dir_fd=directory)
        os.fsync(directory)


class EvidenceStore:
    """Create the final root directory only. Its parent must already exist."""

    def __init__(self, root, *, read_only=False):
        path = Path(root).absolute()
        if ".." in path.parts or not path.name:
            raise Hold("Unsafe evidence root")
        # Darwin's system temporary roots are aliases. Walk the real directories.
        if sys.platform == "darwin" and path.parts[1] in {"var", "tmp"}:
            path = Path("/private", *path.parts[1:])
        self.root = path
        self._read_only = read_only
        for section in ("objects", "bindings"):
            # File-only copies of unsigned trials omit the empty bindings
            # directory. A request to resolve a missing binding still fails.
            if (
                read_only
                and section == "bindings"
                and not os.path.lexists(path / section)
            ):
                continue
            with self._directory(section, create=not read_only):
                pass

    @contextmanager
    def _directory(self, section, *, create=False):
        # Open every component without following links, including after setup.
        try:
            with ExitStack() as cleanup:
                parent = None
                components = (*self.root.parts, section)
                for depth, part in enumerate(components):
                    if create and depth >= len(components) - 2:
                        try:
                            os.mkdir(part, 0o700, dir_fd=parent)
                        except FileExistsError:
                            pass
                        os.fsync(parent)
                    parent = os.open(part, DIRECTORY, dir_fd=parent)
                    cleanup.callback(os.close, parent)
                    if depth >= len(components) - 2:
                        info = os.fstat(parent)
                        if (
                            info.st_uid != os.geteuid()
                            or stat.S_IMODE(info.st_mode) != 0o700
                        ):
                            raise Hold("Private evidence directory required")
                yield parent
        except (OSError, ValueError) as exc:
            raise Hold("Evidence storage unavailable or unsafe") from exc

    def ingest(self, stream, digest, size):
        """Stream exact externally pinned bytes through a create-only commit."""
        if self._read_only:
            raise Hold("Read-only evidence store")
        key = _pin(digest, size)
        with self._directory("objects") as directory:
            _publish(directory, key, stream, digest, size)
        return self.root / "objects" / key

    def open(self, digest, size):
        """Return the verified file descriptor at offset zero. Close after use."""
        key = _pin(digest, size)
        with self._directory("objects") as directory:
            return _verified(directory, key, digest, size)

    def verify(self, digest, size):
        """Stream-check a stored object. Use open() for a subsequent trusted read."""
        with self.open(digest, size):
            return self.root / "objects" / digest[7:]

    def receipt(self, document):
        """Store canonical JSON bytes. The returned pin alone grants no trust."""
        data = _canonical(document)
        pin = _digest(data), len(data)
        self.ingest(io.BytesIO(data), *pin)
        return pin

    def bind(self, name, digest, size):
        """Permanently associate a name with a verified object, idempotently."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise Hold("Invalid evidence binding name")
        if self._read_only:
            raise Hold("Read-only evidence store")
        self.verify(digest, size)
        data = _binding(name, digest, size)
        with self._directory("bindings") as directory:
            _publish(directory, name, io.BytesIO(data), _digest(data), len(data))
        return self.root / "bindings" / name

    def resolve(self, name):
        """Check the binding and referenced bytes before returning the pin."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise Hold("Invalid evidence binding name")
        with (
            self._directory("bindings") as directory,
            _reader(directory, name) as stream,
        ):
            data = stream.read(1025)
            if len(data) > 1024:
                raise Hold("Oversized evidence binding")
            try:
                doc = json.loads(data)
                pin = doc["digest"], doc["size"]
            except (ValueError, TypeError, KeyError) as exc:
                raise Hold("Malformed evidence binding") from exc
            if data != _binding(name, *pin):
                raise Hold("Damaged evidence binding")
        self.verify(*pin)
        return pin
