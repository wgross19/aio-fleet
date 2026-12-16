"""Run a single reviewed task with at most one secret delivered over stdin."""

import os
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path("/opt/fleet")
sys.path.insert(0, str(ROOT / "src"))

from aio_fleet import nas_worker as worker
from aio_fleet.nas_archive import require

ROLES = {
    "collect": "actions-read",
    "stage": "worker",
    "recover": "recovery",
    "package": None,
}


@contextmanager
def credential(role, stream):
    """One short-lived file in an empty, owner-only tmpfs. Close it on failure."""
    if role is None:
        yield
        return
    folder = worker.CREDENTIALS
    info = folder.lstat()
    require(
        role in {"actions-read", "worker", "recovery"}
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700
        and not any(folder.iterdir()),
        "Empty private credential mount required",
    )
    mounts = Path("/proc/self/mountinfo").read_text().splitlines()
    require(
        any(line.split()[4] == str(folder) and " - tmpfs " in line for line in mounts),
        "Credentials require a temporary memory filesystem",
    )
    raw = stream.read(513)
    require(0 < len(raw) <= 512, "Invalid credential size")
    path = folder / role
    out = path.open("xb")
    try:
        with out:
            out.write(raw)
        yield
    finally:
        path.unlink(missing_ok=True)


def selftest():
    """Prove the unprivileged runtime can verify a local signature offline."""
    import botocore.session
    import yaml

    from aio_fleet.evidence_store import EvidenceStore, _canonical
    from aio_fleet.nas_archive import FINGERPRINT
    from aio_fleet.nas_retention import nas

    require(
        os.geteuid() == 1000 and worker.CREDENTIALS.is_dir(),
        "Run as the archive worker",
    )
    require(
        len(worker.APPS) == 3 and nas.FINGERPRINT == FINGERPRINT, "Inconsistent policy"
    )
    for name in worker.APPS:
        repo = worker.load_manifest(Path("fleet.yml")).repo(name)
        require(repo.github_repo == "wgross19/" + name, "Unexpected repo")
    require(
        yaml.safe_load(Path("tests/fixtures/catalog-history.yml").read_bytes()),
        "Missing saved templates",
    )
    require(worker.gate.policy()["schema"] == 1, "Missing policy")
    require(
        botocore.session.get_session().get_service_model("s3").service_name == "s3",
        "Missing S3 protocol",
    )
    with tempfile.TemporaryDirectory() as root:
        key = Path(root) / "test"
        command = "/usr/bin/ssh-keygen"
        subprocess.run(
            [command, "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
            check=True,
            timeout=15,
        )
        public = " ".join(key.with_suffix(".pub").read_text().split()[:2])
        doc = {"purpose": "offline-worker-test"}
        proof = subprocess.run(
            [
                command,
                "-Y",
                "sign",
                "-n",
                worker.custody.NAMESPACE,
                "-f",
                str(key),
                "-",
            ],
            input=_canonical(doc),
            check=True,
            capture_output=True,
            timeout=15,
        )
        worker.field.signed(
            public, doc, proof.stdout.decode(), worker.custody.NAMESPACE
        )
        store = EvidenceStore(Path(root) / "private")
        store.verify(*store.receipt(doc))
        import io

        with credential("recovery", io.BytesIO(b"example-only")):
            worker.isolate("recovery")
        require(not any(worker.CREDENTIALS.iterdir()), "Unexpected credential residue")
    print("Offline worker verified", FINGERPRINT)


def run(args):
    require(os.geteuid() == 1000 and Path.cwd() == ROOT, "Unexpected worker context")
    if args == ["selftest"]:
        selftest()
        return
    require(len(args) == 5 and args[0] in ROLES, "Check mode and arguments")
    with credential(ROLES[args[0]], sys.stdin.buffer):
        worker.run(args)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        run(sys.argv[1:])
    except Exception as exc:  # noqa: BLE001 - hide credential and filesystem details
        raise SystemExit(
            "Archive worker stopped ("
            + type(exc).__name__
            + "). Check the approved role and inputs."
        ) from None
