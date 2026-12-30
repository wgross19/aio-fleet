"""Promote only the exact, owner-reviewed Actions artifacts while still live."""

import os
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from aio_fleet import docker_manager, previous_image, release_bundle
from aio_fleet import field_evidence as field
from aio_fleet import release_chain as chain
from aio_fleet import release_controller as control
from aio_fleet import release_gate as guard
from aio_fleet import release_origin as origin
from aio_fleet import sealed_transfer as transfer
from aio_fleet.hosted_receipts import positive
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold
from aio_fleet.public_release import decide
from aio_fleet.registry_transport import Grants
from aio_fleet.release_build import check_storage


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


def current_time():
    return datetime.now(UTC)


def reviewed_state(repo, source, build, report, *, recovering):
    # Only a previously bound, byte-identical report can outlive its 72h window.
    now = (
        datetime.fromisoformat(report["measured_at"]) if recovering else current_time()
    )
    return field.measurements(
        repo,
        source,
        build,
        report,
        now,
        {"review": "registry-publish", "evidence": "sha256:" + transaction(report)},
    )


def check_records(ledger, row):
    active = ledger.data["active"]
    records = active["records"]
    if set(records) - {"source", "build", "evidence", "distribution"}:
        raise Hold("Release has advanced beyond transfer")
    if "build" not in records:
        if set(records) != {"source"} or active["image"]:
            raise Hold("Incomplete prior transfer")
        return
    if (
        transaction(records["build"]["custody"]) != transaction(row)
        or (
            "evidence" in records
            and transaction(records["evidence"]) != transaction(row)
        )
        or (
            "evidence" not in records and ("distribution" in records or active["image"])
        )
    ):
        raise Hold("Different build or qualification for a bound reservation")


def receipt(store, ledger, policy, fleet, key, report):
    """Reconstruct the identical inventory in preflight and after owner approval."""
    check_storage(policy)
    repo = ledger.repo
    _, source = source_record(ledger, policy, key)
    records = ledger.data["active"]["records"]
    prior = records.get("build")
    if prior is None and repo.name == "gbrain-aio":
        from aio_fleet import dind_policy

        dind_policy.preflight(repo, source, key, ledger.head, current_time())
    run = positive(int(report["build_run"]))
    if prior is not None:
        bound = prior["custody"]
        check_records(ledger, bound)
        if bound["build"] != run or bound["report"] != transaction(report):
            raise Hold("Different build or qualification for a bound reservation")
        fleet = bound["fleet"]
    build, objects = field.inspect_run(store, repo, source, key, run, fleet)
    state = reviewed_state(repo, source, build, report, recovering=prior is not None)
    docker_manager.check_layers(store, report)
    envelope, proof, pins = field.bundle(
        store, repo, source, build, objects, {"document": report}, state
    )
    predecessors, _ = previous_image.capture(
        store,
        previous_image.endpoints(repo.name, origin.Anonymous(repo.name), lambda: False),
        previous_image.target(source),
        current=not ledger.data["active"]["image"],
    )
    fingerprint = transaction(policy["storage"])
    data, root = release_bundle.inventory(
        store, repo, key, envelope, proof, [*pins, *predecessors], fingerprint
    )
    row = {
        "app": repo.name,
        "reservation": key,
        "source": transaction(source),
        "policy": fingerprint,
        "build": run,
        "fleet": fleet,
        "issuer": build["identity"],
        "report": transaction(report),
        "index": build["index"],
        "inventory": list(root),
        "objects": len(data["objects"]) + 1,
        "proof": data["proof"],
        "envelope": data["envelope"],
    }
    decision = state.get("receipts", {}).get(field.GB_CPU, {}).get("decision")
    if decision is not None:
        row["assisted_decision"] = decision
    check_records(ledger, row)
    store.bind(f"production-{repo.name}-{key}", *envelope)
    store.bind(f"approval-{repo.name}-{key}", *store.receipt(row))
    return row


def match_approval(row, expected):
    if transaction(row) != expected:
        raise Hold("Approved Actions receipt changed")


def check_live(repo, row):
    run = row["build"]
    jobs, artifacts = field.requirements(run, {repo.name: field.platform_names(repo)})
    if (
        field.observe(run, field.WORKFLOW, row["fleet"], jobs, artifacts)
        != row["issuer"]
    ):
        raise Hold("Approved Actions artifacts expired or changed")


def verify_local(store, repo, key, source, policy, row, report, *, recovering):
    """Rehash every staged object in the write process before taking the claim."""
    check_storage(policy)
    data = release_bundle.document(store, row["inventory"])
    envelope, proof = release_bundle.verify_bundle(
        store, repo, key, data, row["policy"]
    )
    build = field.retained_build(proof)
    if (
        row["policy"] != transaction(policy["storage"])
        or row["source"] != transaction(source)
        or row["source"] != transaction(proof["approved_source"])
        or row["objects"] != len(data["objects"]) + 1
        or row["app"] != repo.name
        or row["reservation"] != key
        or row["issuer"] != build["identity"]
        or row["build"] != row["issuer"]["id"]
        or row["fleet"] != row["issuer"]["fleet"]
        or row["index"] != envelope["index"]
        or row["report"] != transaction(report)
        or proof["attestation"] != {"document": report}
        or proof["measured_at"] != report["measured_at"]
        or any(data[k] != row[k] for k in ("envelope", "proof"))
        or store.resolve(f"production-{repo.name}-{key}") != tuple(row["envelope"])
    ):
        raise Hold("Staged content differs from the authorized inventory")
    docker_manager.check_layers(store, report)
    state = reviewed_state(repo, source, build, report, recovering=recovering)
    if (
        row.get("assisted_decision")
        != state.get("receipts", {}).get(field.GB_CPU, {}).get("decision")
        or transaction(state) != transaction(envelope["qualification"])
        or source["previous"] != envelope["previous"]
        or build["size"] != envelope["size"]
    ):
        raise Hold("Unqualified inventory")
    return {"custody": row, "state": state, "index": envelope["index"]}


class MigrationAuthority(control.Authority):
    """Renew both protected reviews throughout this one promotion."""

    def full(self):
        guard.environment(
            guard.CONTROL, self.policy["controller"]["environment"], self.run
        )
        super().full()


def grants(repo):
    return Grants(
        repo.name,
        os.environ.pop("FLEET_DOCKERHUB_USERNAME"),
        os.environ.pop("FLEET_DOCKERHUB_TOKEN"),
        os.environ["GITHUB_ACTOR"],
        os.environ["GH_TOKEN"],
    )


def publish(ledger, policy, fleet, run, key, report, recover, expected, store):
    repo = ledger.repo
    row = release_bundle.document(store, store.resolve(f"approval-{repo.name}-{key}"))
    check_records(ledger, row)
    match_approval(row, expected)
    _, source = source_record(ledger, policy, key)
    prior = ledger.data["active"]["records"].get("build")
    if prior is None and row["fleet"] != fleet:
        raise Hold("Build is not from current Fleet main")
    build = verify_local(
        store, repo, key, source, policy, row, report, recovering=prior is not None
    )
    if prior is not None and transaction(prior) != transaction(build):
        raise Hold("Bound qualification changed")
    check_live(repo, row)
    authority = (
        MigrationAuthority
        if repo.name == "gbrain-aio" and key == field.GB_RESERVATION
        else control.Authority
    )
    live = authority(repo, "read", policy, fleet, run, source["state"]["main_sha"])
    live.full()
    if "build" not in ledger.data["active"]["records"]:
        # A changed source must not consume the one-time build slot.
        refresh(ledger, policy, key)
    credentials = grants(repo)
    # The first writer claim also pins the build, even if the runner stops here.
    with control.claim(ledger, live, recover, promotion=(key, build)) as owner:
        refresh(ledger, policy, key)
        check_records(ledger, row)
        check_live(repo, row)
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
