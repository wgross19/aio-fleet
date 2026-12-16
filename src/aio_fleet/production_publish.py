"""Release only independently restored images under a protected channel claim.

The reviewed policy selects either locked cloud recovery or a signed NAS
readback with replay of the original live Actions artifacts. Only the cloud
route can recover automatically after the original artifacts expire.
The transfer process needs neither cloud credentials nor an application checkout.
"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

from aio_fleet import archive_release as archive
from aio_fleet import locked_archive as locked
from aio_fleet import nas_release, release_gate
from aio_fleet import release_chain as chain
from aio_fleet import release_controller as control
from aio_fleet import release_origin as origin
from aio_fleet import sealed_transfer as transfer
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold
from aio_fleet.public_release import SHA, decide
from aio_fleet.registry_transport import Grants
from aio_fleet.release_gate import ARCHIVE


def source_record(ledger, policy, key):
    active = ledger.data["active"]
    repo = ledger.repo
    if (
        not active
        or transaction(ledger.data["initial"])
        != policy["channels"][repo.name]["activation"]
        or active["id"] != key
    ):
        raise Hold("Expected the reviewed initial state and active reservation")
    entry = control.entry(repo, active, key)
    source = active["records"]["source"]
    state = source["state"]
    if (
        source != {**active["origin"], "state": state}
        or state["version"] != active["claim"]["version"]
        or state["upstream_sha"] != active["claim"]["upstream_sha"]
        or decide(repo, state).action != "build_candidate"
    ):
        raise Hold("Inconsistent bound source")
    return entry, source


def refresh(ledger, policy, key):
    repo = ledger.repo
    entry, source = source_record(ledger, policy, key)
    state = source["state"]
    chain.refresh(repo, entry)
    observed = chain.collect(
        repo,
        entry,
        source["base"],
        state["source_pr"]["number"],
        state["release_pr"]["number"],
    )
    if transaction(observed) != transaction(state):
        raise Hold("Signed source, checks or catalog changed")
    if not ledger.data["active"]["image"]:
        origin.validate(repo, source)
    return source


def receipt(ledger, policy, fleet, key, run):
    """Do not fetch a replacement workflow artifact once a candidate is pinned."""
    repo = ledger.repo
    _, source = source_record(ledger, policy, key)
    records = ledger.data["active"]["records"]
    if set(records) - {"source", "build", "evidence", "distribution"}:
        raise Hold("Release has advanced beyond transfer")
    if "build" not in records:
        if set(records) != {"source"} or ledger.data["active"]["image"]:
            raise Hold("Incomplete prior transfer")
        with TemporaryDirectory() as tmp:
            if release_gate.single_host(policy):
                return nas_release.receipt(
                    EvidenceStore(Path(tmp) / "custody"),
                    repo,
                    key,
                    source,
                    policy,
                    fleet,
                    ledger.head,
                    run,
                )
            return archive.custody(
                EvidenceStore(Path(tmp) / "custody"),
                repo,
                key,
                source,
                policy,
                fleet,
                run,
            )
    # Bind the complete receipt at the first ledger transition. Even a crash
    # before the next transition cannot leave a partially replaceable build.
    row = records["build"]["custody"]
    issuer = row["issuer"]
    if (
        ("evidence" in records and records["evidence"] != row)
        or (
            "evidence" not in records
            and ("distribution" in records or ledger.data["active"]["image"])
        )
        or issuer["id"] != run
        or issuer["path"]
        != (release_gate.NAS_ARCHIVE if release_gate.single_host(policy) else ARCHIVE)
        or issuer["attempt"] != 1
        or not SHA.fullmatch(issuer["fleet"])
    ):
        raise Hold("Different archived build or issuer")
    if release_gate.single_host(policy):
        return nas_release.prior(repo, key, source, policy, row, run)
    archive._custody(
        {k: v for k, v in row.items() if k != "issuer"},
        repo,
        key,
        source,
        policy,
        issuer["fleet"],
        run,
    )
    return row


def match_approval(row, expected):
    if transaction(row) != expected:
        raise Hold("Approved archive receipt changed")


def verify_local(store, repo, key, source, policy, row):
    """Rehash retained bytes and revalidate the attestation in the write process."""
    if release_gate.single_host(policy):
        nas_release.prior(repo, key, source, policy, row, row["archive"])
    data = locked._document(store, row["inventory"])
    envelope, proof = locked.verify_bundle(store, repo, key, data, row["policy"])
    if (
        row["policy"] != policy["archive"]["policy"]
        or row["source"] != transaction(source)
        or row["objects"] != len(data["objects"]) + 1
        or row["app"] != repo.name
        or row["reservation"] != key
        or any(data[k] != row[k] for k in ("envelope", "proof"))
        or store.resolve(f"production-{repo.name}-{key}") != tuple(row["envelope"])
    ):
        raise Hold("Restored content differs from the authorized inventory")
    state = archive.check_proof(
        repo, source, policy, key, envelope, proof, row["build"], row["fleet"]
    )
    if decide(repo, state).action != "stage_dockerhub":
        raise Hold("Unqualified inventory")
    return {"custody": row, "state": state, "index": envelope["index"]}


def restore(vault, store, repo, key, source, policy, row):
    result, _, _ = locked.restore(vault, store, repo, key, row["inventory"])
    if result["origin"] != "read" or any(
        row[k] != result[k]
        for k in ("inventory", "envelope", "proof", "policy", "objects")
    ):
        raise Hold("Different primary and recovery inventories")
    return verify_local(store, repo, key, source, policy, row)


def grants(repo):
    return Grants(
        repo.name,
        os.environ.pop("FLEET_DOCKERHUB_USERNAME"),
        os.environ.pop("FLEET_DOCKERHUB_TOKEN"),
        os.environ["GITHUB_ACTOR"],
        os.environ["GH_TOKEN"],
    )


def publish(ledger, policy, fleet, run, key, archive_run, recover, expected, store):
    repo = ledger.repo
    row = receipt(ledger, policy, fleet, key, archive_run)
    match_approval(row, expected)
    _, source = source_record(ledger, policy, key)
    build = verify_local(store, repo, key, source, policy, row)
    live = control.Authority(
        repo, "read", policy, fleet, run, source["state"]["main_sha"]
    )
    live.full()
    if "build" not in ledger.data["active"]["records"]:
        # A changed source must not consume the one-time build slot.
        refresh(ledger, policy, key)
    credentials = grants(repo)
    # Pin the original build with the writer claim. A NAS signature binds
    # the pre-claim ledger head and cannot be reissued by this controller.
    with control.claim(ledger, live, recover, promotion=(key, build)) as owner:
        refresh(ledger, policy, key)
        match_approval(receipt(ledger, policy, fleet, key, archive_run), expected)
        owner.bind(key, "evidence", row)
        live.full()
        pin = tuple(row["envelope"])

        def authorized(app, reservation, approved):
            return (
                (app, reservation, approved) == (repo.name, key, pin)
                and transaction(ledger.data["active"]["records"]["evidence"])
                == expected
                and ledger.data["active"]["records"]["build"] == build
            )

        with TemporaryDirectory(dir=store.root) as root:
            result = transfer.distribute(
                repo,
                store,
                Path(root),
                pin,
                authorized,
                owner=owner,
                grants=credentials,
                rehearsal=False,
            )
        state = build["state"]
        if result != dict.fromkeys(("dockerhub", "ghcr"), state["candidate"]):
            raise Hold("Missing verified destination manifests")
        owner.bind(
            key, "distribution", {"index": build["index"], "destinations": result}
        )
        live.full()
    return (
        "Verified both registries at " + build["index"] + ". Public smoke is required."
    )
