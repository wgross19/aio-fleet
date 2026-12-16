"""Move a validated release to the primary and prove an isolated replica restore.

The two authorized sessions run on separate machines. Never use a signed
report from the dispatch on its own. Inspect the authenticated build, its
bytes, and the reserved source again before the first cloud write.
"""

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from aio_fleet import previous_image
from aio_fleet.archive_audit import checked_zip
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.field_evidence import inspect_run, recheck, seal, signed
from aio_fleet.hosted_receipts import download, observe, positive
from aio_fleet.journal import transaction
from aio_fleet.locked_archive import LIMIT, Vault, _pin, restore, save
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST
from aio_fleet.release_build import stable
from aio_fleet.release_gate import ARCHIVE, ROLES, cloud_target, environment, gate
from aio_fleet.release_ledger import Ledger
from aio_fleet.release_origin import Anonymous
from aio_fleet.sealed_transfer import _unique

JOBS = {
    "preflight": ("ubuntu-24.04", ("Check reservation and signed request",)),
    "ingest": (
        "ubuntu-24.04",
        (
            "Verify all native archives before cloud access",
            "Store locked inventory last",
        ),
    ),
    "restore": (
        "ubuntu-24.04",
        (
            "Approve backup read",
            "Restore exact versions from the separate account",
            "Retain custody receipt",
        ),
    ),
}


def _custody(data, repo, key, source, policy, fleet, run):
    if (
        set(data)
        != {
            "app",
            "reservation",
            "source",
            "fleet",
            "archive",
            "build",
            "inventory",
            "envelope",
            "proof",
            "policy",
            "objects",
            "origin",
            "versions",
        }
        or data["app"] != repo.name
        or data["reservation"] != key
        or data["source"] != transaction(source)
        or data["fleet"] != fleet
        or data["archive"] != run
        or data["policy"] != policy["archive"]["policy"]
        or data["origin"] != "restore"
        or positive(data["objects"]) < 4
        or not DIGEST.fullmatch(data["versions"])
        or positive(data["build"]) == run
    ):
        raise Hold("Unverified custody record")
    for name in ("inventory", "envelope", "proof"):
        _pin(data[name], LIMIT)
    return data


def custody(store, repo, key, source, policy, fleet, run):
    """Accept the restore job's immutable artifact, never dispatch-supplied pins."""
    name = f"custody-{positive(run)}-1"
    observed = observe(run, ARCHIVE, fleet, JOBS, {name: 32768})
    for purpose in ("ingest", "restore"):
        environment(ROLES[purpose], policy["archive"][purpose], run)
    pin = observed["artifacts"][name]
    path = download(store, pin)
    with checked_zip(path, pin["digest"], {"custody.json": 16384}) as archive:
        data = json.loads(archive.read("custody.json"), object_pairs_hook=_unique)
    if observed != observe(run, ARCHIVE, fleet, JOBS, {name: 32768}):
        raise Hold("Custody issuer changed")
    return {**_custody(data, repo, key, source, policy, fleet, run), "issuer": observed}


def check_proof(repo, source, policy, key, envelope, proof, build, fleet):
    if (
        envelope["reservation"] != key
        or envelope["build_run"] != str(build)
        or proof["identity"]["fleet"] != fleet
        or proof["identity"]["id"] != build
    ):
        raise Hold("Unexpected custody subject")
    return recheck(repo, source, envelope, proof, policy["attestor"])


def _input(policy, key, app, build):
    raw = os.environ["SIGNED_RESULT"]
    if not 0 < len(raw.encode()) <= 48000:
        raise Hold("Missing or oversized signed test result")
    record = json.loads(raw, object_pairs_hook=_unique)
    doc = record["document"]
    if (
        set(record) != {"document", "signature"}
        or doc["repo"] != "wgross19/" + app
        or doc["reservation"] != key
        or doc["build_run"] != str(build)
    ):
        raise Hold("Wrong attestation identity")
    signed(policy["attestor"], doc, record["signature"])
    return record


def main(stage):
    if stage not in ("preflight", "stage", "ingest", "backup", "restore"):
        raise Hold("Unknown archive stage")
    app, key = os.environ["APP"], os.environ["RESERVATION"]
    build = positive(int(os.environ["BUILD_RUN"]))
    purpose = "restore" if stage in ("backup", "restore") else "ingest"

    def check():
        return gate(app, ARCHIVE, purpose, approved=stage != "preflight")

    policy, fleet, run = check()
    repo = load_manifest(Path("fleet.yml")).repo(app)
    ledger = Ledger(repo)
    stable(repo, key, ledger)
    source = ledger.data["active"]["records"]["source"]
    if stage == "preflight":
        gate(app, ARCHIVE, "restore")
        _input(policy, key, app, build)
        return
    config = cloud_target(policy, purpose, export=stage in ("stage", "backup"))
    if stage == "backup":
        return
    root = Path(os.environ["RUNNER_TEMP"])
    store = EvidenceStore(root / "sealed")
    request = root / "ingest.json"
    if stage == "stage":
        attestation = _input(policy, key, app, build)
        proof, objects = inspect_run(store, repo, source, key, build, fleet)
        envelope, proof_pin, pins = seal(
            store,
            repo,
            source,
            proof,
            objects,
            attestation,
            policy["attestor"],
            datetime.now(UTC),
        )
        # Archive exactly the prior latest, even if it was a manual release.
        # Only anonymous reads are needed, before any cloud session exists.
        prior, _ = previous_image.capture(
            store,
            previous_image.endpoints(app, Anonymous(app), lambda: False),
            previous_image.target(source),
        )
        pins.extend(prior)
        with request.open("xb") as f:
            f.write(
                _canonical(
                    {
                        "key": key,
                        "source": transaction(source),
                        "envelope": list(envelope),
                        "proof": list(proof_pin),
                        "objects": [list(pin) for pin in pins],
                    }
                )
            )
        return
    vault = Vault(config, policy["archive"]["policy"], purpose, f"fleet-{run}-1")
    if stage == "ingest":
        prepared = json.loads(request.read_bytes(), object_pairs_hook=_unique)
        if prepared["key"] != key or prepared["source"] != transaction(source):
            raise Hold("Source changed before ingestion")
        pin = save(
            vault,
            store,
            repo,
            key,
            prepared["envelope"],
            prepared["proof"],
            prepared["objects"],
        )
        check()
        stable(repo, key, ledger)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
            print("root=" + pin[0], file=out)
            print("size=" + str(pin[1]), file=out)
        return
    inventory = (os.environ["INVENTORY"], int(os.environ["INVENTORY_SIZE"]))
    result, envelope, proof = restore(vault, store, repo, key, inventory)
    check_proof(repo, source, policy, key, envelope, proof, build, fleet)
    receipt = _custody(
        {
            **result,
            "app": app,
            "source": transaction(source),
            "reservation": key,
            "archive": run,
            "build": build,
            "fleet": fleet,
        },
        repo,
        key,
        source,
        policy,
        fleet,
        run,
    )
    check()
    stable(repo, key, ledger)
    with (root / "custody.json").open("xb") as f:
        f.write(_canonical(receipt))


if __name__ == "__main__":
    main(sys.argv[1])
