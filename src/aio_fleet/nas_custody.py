"""Collect and authenticate release material without a runner connection to the NAS.

A qualification signer attests to test results. A separate recovery signer
attests to one successful version-specific restore under the single-host
policy. Neither signature grants publication, registry access or retention.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

from aio_fleet import field_evidence as field
from aio_fleet import locked_archive as bundle
from aio_fleet import nas_archive as nas
from aio_fleet import previous_image
from aio_fleet import release_chain as chain
from aio_fleet.archive_release import check_proof
from aio_fleet.evidence_store import _canonical
from aio_fleet.hosted_receipts import positive
from aio_fleet.journal import transaction
from aio_fleet.nas_archive import require
from aio_fleet.public_release import DIGEST, SHA
from aio_fleet.release_build import policy, stable
from aio_fleet.release_origin import Anonymous
from aio_fleet.release_owner import REPOSITORY
from aio_fleet.sealed_transfer import _unique
from aio_fleet.upstream import http_json

NAMESPACE = "aio-fleet-unraid-recovery-v1"


class Snapshot:
    """Read one pinned ledger through GETs. No checkout, git hooks or write token."""

    def __init__(self, repo, head, read=http_json):
        bundle._route(repo.name, "0" * 64)
        self.repo = repo
        self.read = read
        self.root = chain.github(REPOSITORY)
        self.head = chain.oid(head)
        require(self._remote() == head, "Stale ledger")
        commit = read(self.root + "/git/commits/" + head)
        tree = chain.oid(commit["tree"]["sha"])
        observed, files = chain.tree(REPOSITORY, tree, read)
        require(
            commit["sha"] == head
            and tree == observed
            and set(files) == {"release.json"},
            "Invalid ledger tree",
        )
        self.data = json.loads(
            chain.file_at(REPOSITORY, files, "release.json", read),
            object_pairs_hook=_unique,
        )
        require(
            self.data["schema"] == 1
            and self.data["repo"] == repo.github_repo
            and self._remote() == head,
            "Wrong or changing release ledger",
        )

    def _remote(self):
        obj = self.read(self.root + "/git/ref/heads/factory-release-" + self.repo.name)[
            "object"
        ]
        require(obj["type"] == "commit", "Missing ledger commit")
        return chain.oid(obj["sha"])


def validate_keys(attestor, recovery):
    require(
        field.check_key(attestor) != field.check_key(recovery),
        "The field and recovery signers must be separate",
    )


def verify_checkout(fleet, read=http_json):
    """Pin all three packaged inputs to the reviewed Fleet commit."""
    require(chain.tip(REPOSITORY, read) == chain.oid(fleet), "Stale Fleet revision")
    root = chain.github(REPOSITORY)
    remote = read(root + "/git/commits/" + fleet)
    require(remote["sha"] == fleet, "Different Fleet checkout")
    tree = chain.oid(remote["tree"]["sha"])
    result, files = chain.tree(REPOSITORY, tree, read)
    require(result == tree, "Unexpected Fleet tree")

    def check(folder, entries, name):
        local = folder / name
        require(
            local.is_file()
            and not local.is_symlink()
            and entries.get(name)
            == ("100644", "blob", chain.blob_id(local.read_bytes())),
            "Local Fleet policy, package manifest or saved templates changed",
        )

    folder = Path(".")
    for name in ("production.json", "fleet.yml"):
        check(folder, files, name)
    for name in ("tests", "fixtures"):
        folder /= name
        require(
            folder.is_dir()
            and not folder.is_symlink()
            and files.get(name, ())[:2] == ("040000", "tree"),
            "Invalid saved template directory",
        )
        subtree = files[name][2]
        observed, files = chain.tree(REPOSITORY, subtree, read)
        require(observed == subtree, "Different saved template tree")
    check(folder, files, "catalog-history.yml")


def source_at(repo, key, fleet, head):
    verify_checkout(fleet)
    ledger = Snapshot(repo, head)
    stable(repo, key, ledger)
    # The publisher also imports the local receipt verifier. Load only its
    # read-only reservation validator here, after module initialization.
    from aio_fleet.production_publish import source_record

    require(
        "initial" in ledger.data and ledger.data["active"].get("origin"),
        "Missing protected origin",
    )
    _, source = source_record(ledger, policy(), key)
    return source


def assemble(
    store, repo, key, source, fleet, run, signed, attestor, now, *, current=True
):
    """Outbound only. Read the original successful Actions ZIPs, never a rebuild."""
    build, objects = field.inspect_run(store, repo, source, key, positive(run), fleet)
    env, proof, pins = field.seal(
        store, repo, source, build, objects, signed, attestor, now
    )
    prior, _ = previous_image.capture(
        store,
        previous_image.endpoints(repo.name, Anonymous(repo.name), lambda: False),
        previous_image.target(source),
        current=current,
    )
    return nas.prepare(store, repo, key, env, proof, [*pins, *prior])


def collect(store, repo, key, fleet, head, run, signed, attestor):
    source = source_at(repo, key, fleet, head)
    root = assemble(
        store, repo, key, source, fleet, run, signed, attestor, datetime.now(UTC)
    )
    require(
        _canonical(source) == _canonical(source_at(repo, key, fleet, head)),
        "Source changed while retrieving release evidence",
    )
    return root


def subject(repo, key, head, fleet, source, run, envelope, receipt, attestor, recovery):
    validate_keys(attestor, recovery)
    bundle._route(repo.name, key)
    require(
        receipt.keys()
        == {
            "format",
            "origin",
            "policy",
            "repo",
            "reservation",
            "inventory",
            "envelope",
            "proof",
            "objects",
            "versions",
        }
        and receipt["format"] == "nas-inventory-v1"
        and receipt["origin"] == nas.ORIGIN
        and receipt["policy"] == nas.FINGERPRINT
        and receipt["repo"] == repo.github_repo
        and receipt["reservation"] == key
        and 4 <= positive(receipt["objects"]) <= nas.MAX_COUNT
        and DIGEST.fullmatch(receipt["versions"])
        and envelope["reservation"] == key
        and envelope["build_run"] == str(positive(run))
        and envelope["repo"] == repo.github_repo
        and envelope["scope"] == "production"
        and DIGEST.fullmatch(envelope["index"])
        and source["state"]["version"] == envelope["qualification"]["version"]
        and source["state"]["main_sha"] == envelope["qualification"]["main_sha"],
        "Invalid recovery subject",
    )
    for pin in ("inventory", "envelope", "proof"):
        bundle._pin(receipt[pin], bundle.LIMIT)
    return {
        "purpose": NAMESPACE,
        "ledger": chain.oid(head),
        "fleet": chain.oid(fleet),
        "build": run,
        "receipt": receipt,
        "source": transaction(source),
        "index": envelope["index"],
        "version": source["state"]["version"],
        "attestor": field.check_key(attestor),
        "recovery": field.check_key(recovery),
    }


def verify_material(store, repo, key, root, fleet, run, attestor):
    """Validate the prior image, exact native ZIPs and independent signature offline."""
    data = bundle._document(store, bundle._pin(root, bundle.LIMIT))
    envelope, proof = bundle.verify_bundle(store, repo, key, data, nas.FINGERPRINT)
    source = proof["approved_source"]
    check_proof(
        repo,
        source,
        {"attestor": attestor},
        key,
        envelope,
        proof,
        positive(run),
        chain.oid(fleet),
    )
    field.verify_retained(store, repo, envelope, proof, attestor)
    return source, envelope, proof


def recover(client, store, repo, key, receipt, head, fleet, run, attestor, recovery):
    """Produce a signing request only after a clean version-pinned recovery."""
    validate_keys(attestor, recovery)
    nas.restore(client, store, repo, key, receipt)
    source, envelope, _ = verify_material(
        store, repo, key, receipt["inventory"], fleet, run, attestor
    )
    return subject(
        repo, key, head, fleet, source, run, envelope, receipt, attestor, recovery
    )


def verify_response(signed, expected, recovery):
    """Consume only a separately reviewed statement about this exact restore."""
    require(
        set(signed) == {"document", "signature"}
        and expected["purpose"] == NAMESPACE
        and field.check_key(recovery) == expected["recovery"]
        and expected["attestor"] != expected["recovery"]
        and SHA.fullmatch(expected["ledger"])
        and _canonical(signed["document"]) == _canonical(expected),
        "Different recovery request or signer",
    )
    return field.signed(recovery, expected, signed["signature"], NAMESPACE)
