"""Separate outbound collection, local storage and independent readback.

Start each mode in its own short lived process on the archive host. Only
collection needs Internet access. None of these commands has a signing key,
a registry login, a ledger writer or a way to dispatch a release.
"""

import argparse
import json
import os
import re
import stat
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from aio_fleet import field_evidence as field
from aio_fleet import nas_archive as nas
from aio_fleet import nas_custody as custody
from aio_fleet import release_gate as gate
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.hosted_receipts import positive
from aio_fleet.journal import transaction
from aio_fleet.manifest import load_manifest
from aio_fleet.nas_archive import require
from aio_fleet.public_release import SHA
from aio_fleet.publisher_policy import APPS
from aio_fleet.sealed_transfer import _unique
from aio_fleet.upstream import github_token

CREDENTIALS = Path("/run/fleet-credentials")
MAX_REQUEST = 48000


def load(path):
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_REQUEST,
            "Missing or oversized request",
        )
        data = stream.read(MAX_REQUEST + 1)
    require(len(data) == info.st_size, "Input changed")
    doc = json.loads(data, object_pairs_hook=_unique)
    require(isinstance(doc, dict), "Require a JSON object")
    return doc


def validate(request, repo):
    require(
        set(request)
        == {"app", "ledger", "fleet", "build", "reservation", "attestor", "recovery"}
        and request["app"] == repo.name
        and repo.name in APPS
        and repo.github_repo == "wgross19/" + repo.name
        and SHA.fullmatch(request["ledger"])
        and SHA.fullmatch(request["fleet"])
        and positive(request["build"])
        and re.fullmatch("[0-9a-f]{64}", request["reservation"]),
        "Check the reviewed reservation and run",
    )
    custody.validate_keys(request["attestor"], request["recovery"])
    settings = gate.policy()
    gate.enrolled(repo.name, settings)
    require(
        gate.single_host(settings)
        and request["attestor"] == settings["attestor"]
        and request["recovery"] == settings["archive"]["recovery_key"],
        "The signing authorities must match reviewed Fleet policy",
    )


def isolate(role):
    require(
        role in {"actions-read", "worker", "recovery"}
        and not any(
            name.startswith(
                (
                    "GITHUB_",
                    "AWS_",
                    "BOTO_",
                    "RUNNER_",
                    "FLEET_",
                    "AIO_FLEET_",
                    "DOCKER_",
                    "GH_",
                )
            )
            or name in ("APP_TOKEN", "SSH_AUTH_SOCK")
            for name in os.environ
        )
        and not CREDENTIALS.is_symlink()
        and list(CREDENTIALS.iterdir()) == [CREDENTIALS / role],
        "Use only the selected role in an isolated, non-runner process",
    )
    return CREDENTIALS / role


@contextmanager
def actions():
    """Read only the mounted Actions reader. Do not fall back to a user CLI."""
    path = isolate("actions-read")
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) in (0o400, 0o600)
            and info.st_size <= 512,
            "Private Actions credential required",
        )
        raw = stream.read(513)
    require(
        len(raw) == info.st_size and re.fullmatch(rb"[A-Za-z0-9_-]{20,511}\n?", raw),
        "Invalid Actions credential file",
    )
    github_token.cache_clear()
    try:
        os.environ["GH_TOKEN"] = raw.decode("ascii").rstrip("\n")
        yield
    finally:
        os.environ.pop("GH_TOKEN", None)
        github_token.cache_clear()


def package(store, repo, request, response):
    """Form the public workflow input offline from a complete independent restore."""
    require(
        not os.path.lexists(CREDENTIALS) or not any(CREDENTIALS.iterdir()),
        "Unmount all credentials before packaging",
    )
    key, fleet, head, run = (
        request[k] for k in ("reservation", "fleet", "ledger", "build")
    )
    attestor, recovery = request["attestor"], request["recovery"]
    receipt = response["document"]["receipt"]
    source, envelope, proof = custody.verify_material(
        store, repo, key, receipt["inventory"], fleet, run, attestor
    )
    inventory = custody.bundle._document(store, receipt["inventory"])
    require(
        inventory["envelope"] == receipt["envelope"]
        and inventory["proof"] == receipt["proof"]
        and len(inventory["objects"]) + 1 == receipt["objects"],
        "The restored inventory differs from the recovery request",
    )
    field.verify(
        repo,
        source,
        field.retained_build(proof),
        proof["attestation"],
        attestor,
        datetime.now(UTC),
    )
    expected = custody.subject(
        repo, key, head, fleet, source, run, envelope, receipt, attestor, recovery
    )
    custody.verify_response(response, expected, recovery)
    payload = {"qualification": proof["attestation"], "recovery": response}
    require(len(_canonical(payload)) <= MAX_REQUEST, "Oversized public receipt")
    return payload


def execute(mode, repo, request, payload, store):
    validate(request, repo)
    key, fleet, head, run = (
        request[k] for k in ("reservation", "fleet", "ledger", "build")
    )
    field_key, recovery_key = request["attestor"], request["recovery"]
    if mode == "package":
        return package(store, repo, request, payload)
    if mode == "collect":
        with actions():
            pin = custody.collect(
                store, repo, key, fleet, head, run, payload, field_key
            )
        return {"request": transaction(request), "inventory": list(pin)}
    if mode == "stage":
        require(
            set(payload) == {"request", "inventory"}
            and payload["request"] == transaction(request),
            "Review changed between collection and storage",
        )
        source, _, proof = custody.verify_material(
            store, repo, key, payload["inventory"], fleet, run, field_key
        )
        field.verify(
            repo,
            source,
            field.retained_build(proof),
            proof["attestation"],
            field_key,
            datetime.now(UTC),
        )
        with closing(nas.local_client(isolate("worker"), "worker")) as writer:
            return nas.stage(writer, store, repo, key, payload["inventory"])
    require(mode == "recover", "Unsupported operation")
    with closing(nas.local_client(isolate("recovery"), "recovery")) as reader:
        return custody.recover(
            reader, store, repo, key, payload, head, fleet, run, field_key, recovery_key
        )


def run(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("collect", "stage", "recover", "package"))
    for name in ("request", "input", "store", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args(argv)
    req = load(args.request)
    require(req["app"] in APPS, "Unknown app")
    repo = load_manifest(Path("fleet.yml")).repo(req["app"])
    require(not os.path.lexists(args.output), "Choose a new output path")
    if args.mode in {"stage", "package"}:
        require(
            args.store.is_dir() and not args.store.is_symlink(),
            "Use the existing verified store",
        )
    if args.mode == "recover":
        require(not os.path.lexists(args.store), "Use a new recovery directory")
    doc = execute(args.mode, repo, req, load(args.input), EvidenceStore(args.store))
    with args.output.open("xb") as out:
        out.write(_canonical(doc))
        out.flush()
        os.fsync(out.fileno())


if __name__ == "__main__":
    os.umask(0o077)
    try:
        run()
    except Exception as exc:  # noqa: BLE001 - redact all errors at the process boundary
        # URLs, filesystem details and SDK errors can contain private data.
        raise SystemExit(
            "Archive operation stopped ("
            + type(exc).__name__
            + "). Check the approved inputs and isolated role."
        ) from None
