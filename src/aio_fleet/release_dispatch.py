"""Manual protected controller. No action is inferred from untrusted app data."""

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from aio_fleet import nas_release
from aio_fleet import production_publish as publish
from aio_fleet import release_api as api
from aio_fleet import release_controller as control
from aio_fleet import release_gate as guard
from aio_fleet import release_listing as listing
from aio_fleet import release_origin as origin
from aio_fleet import release_readback as public
from aio_fleet import release_rollback as rollback
from aio_fleet import release_smoke as smoke
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.hosted_receipts import positive
from aio_fleet.journal import transaction
from aio_fleet.locked_archive import Vault
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST, SHA
from aio_fleet.publisher_policy import APPS
from aio_fleet.release_build import policy
from aio_fleet.release_chain import github
from aio_fleet.release_ledger import Ledger
from aio_fleet.release_owner import REPOSITORY, WORKFLOW
from aio_fleet.upstream import http_json

OBSERVE = {"status", "inventory", "catalog-check", "rollback-check"}
VERSIONED = (
    control.EDIT
    | listing.OPERATIONS
    | {"bind-source", "promote", "verify-smoke", "rollback"}
)
PR_IDS = {
    "SOURCE_PR": {"merge-source", "release-pr", "merge-release", "bind-source"},
    "RELEASE_PR": {"merge-release", "bind-source"},
    "ARCHIVE_RUN": {"promote"},
    "SMOKE_RUN": {"verify-smoke"},
    "CATALOG_PR": {"merge-catalog", "finish"},
}


@dataclass(frozen=True)
class Request:
    app: str
    op: str
    key: str
    recover: str
    first: int | None
    second: int | None
    archive: int | None
    smoke: int | None = None
    catalog: int | None = None
    previous: str = ""


def request(env):
    app, op = env["APP"], env["OPERATION"]
    key, recover = env["RESERVATION"], env["RECOVERY_HEAD"]
    previous = env.get("ROLLBACK_TO", "")
    if (
        app not in APPS
        or (not DIGEST.fullmatch(previous) if op == "rollback" else previous != "")
        or op not in control.PREPARE | OBSERVE | VERSIONED
        or (not re.fullmatch("[0-9a-f]{64}", key) if op in VERSIONED else key != "")
        or (recover and (op in OBSERVE | {"bootstrap"} or not SHA.fullmatch(recover)))
        or (op == "recover" and not recover)
    ):
        raise Hold("Unexpected channel, operation, reservation or recovery commit")
    ids = []
    for name, required in PR_IDS.items():
        value = env[name]
        if op in required:
            if not re.fullmatch("[1-9][0-9]{0,18}", value):
                raise Hold("Required positive " + name)
            ids.append(positive(int(value)))
        elif value:
            raise Hold("Unexpected " + name)
        else:
            ids.append(None)
    return Request(app, op, key, recover, *ids, previous=previous)


def drained(app, read=http_json):
    """Reject old publishers even across workflow revisions and runner restarts."""
    root = github(REPOSITORY) + "/actions/"

    def page(path, key):
        result = read(root + path + "per_page=100")
        if result["total_count"] != len(result[key]):
            raise Hold("Cannot prove old writers drained")
        return result[key]

    for status in ("waiting", "pending", "queued", "in_progress", "requested"):
        for row in page(
            "workflows/control-plane.yml/runs?status=" + status + "&", "workflow_runs"
        ):
            if row["path"] != ".github/workflows/control-plane.yml":
                raise Hold("Unexpected publisher queue")
            run = positive(row["id"])
            for job in page(f"runs/{run}/jobs?", "jobs"):
                if job["status"] != "completed" and job["name"].startswith(
                    tuple(
                        prefix + "-registry-publish (" + app + " /"
                        for prefix in ("manual", "poll")
                    )
                ):
                    raise Hold(f"Competing publisher in run {run}")


def fence(ledger, req):
    writer = (ledger.data or {}).get("writer")
    if bool(writer) != bool(req.recover) or (
        req.recover and req.recover != ledger.head
    ):
        raise Hold("Review the exact stopped writer and current ledger head")


def summary(ledger, doc):
    data = ledger.data or {}
    active = data.get("active") or {}
    return {
        "route": doc["channels"][ledger.repo.name]["route"],
        "policy": transaction(doc),
        "enabled": doc["channels"][ledger.repo.name]["route"] == "sealed"
        and os.environ.get("FLEET_ACTIVE_POLICY") == transaction(doc),
        "head": ledger.head or "empty",
        "writer": (data.get("writer") or {}).get("run"),
        "floor": data.get("floor"),
        "closed": data.get("closed"),
        "reservation": active.get("id"),
        "bound": sorted(active.get("records", {})),
        "observations": active.get("verified", []),
    }


def preflight(ledger, doc, fleet, req):
    fence(ledger, req)
    if req.op == "rollback":
        review = rollback.prepare(ledger, doc, req.key, req.previous)
        print("Restore only the reviewed latest", json.dumps(review, sort_keys=True))
        return transaction(review)
    if req.op in listing.OPERATIONS:
        prepared = listing.prepare(ledger, doc, req)
        print("Verified", req.op, "for", req.key)
        if req.op == "release":
            print(
                "Release",
                prepared["expected"]["name"],
                prepared["expected"]["target_commitish"],
            )
        else:
            print(json.dumps(prepared, sort_keys=True))
        return listing.pin(req.op, prepared)
    if req.op == "verify-smoke":
        record = public_record(ledger, doc, fleet, req)
        print("Public pull evidence", record["run"]["id"], sorted(record["receipts"]))
        return transaction(record)
    if req.op == "promote":
        publish.refresh(ledger, doc, req.key)
        row = publish.receipt(ledger, doc, fleet, req.key, req.archive)
        print(
            "Restore only",
            json.dumps(
                {
                    k: row[k]
                    for k in (
                        "build",
                        "archive",
                        "inventory",
                        "envelope",
                        "proof",
                        "objects",
                    )
                },
                sort_keys=True,
            ),
        )
        return transaction(row)
    prepared = control.inspect(ledger, doc, req.op, req.key, req.first, req.second)
    if req.op in control.EDIT:
        phase, base, edits, title, proposal = prepared
        print(
            phase,
            base,
            title,
            "paths",
            sorted(edits),
            "head",
            proposal["sha"] if proposal else "new",
        )
    if req.op == "reserve" and prepared:
        print(
            "Selection",
            prepared[0]["closed"],
            prepared[1],
            (prepared[2] or {}).get("base"),
        )
    if req.op == "bind-source":
        print("Verified release commit", prepared["state"]["main_sha"])
    return control.review_pin(prepared)


def public_record(ledger, doc, fleet, req):
    item = public.live(ledger, doc, req.key)
    if "smoke" in ledger.data["active"]["records"]:
        raise Hold("Public runtime already accepted")
    return smoke.collect(ledger.repo, item, fleet, req.smoke)


def bind_public(ledger, doc, fleet, run, req, expected):
    item = public.subject(ledger, doc, req.key)
    live = control.Authority(ledger.repo, "control", doc, fleet, run, item["source"])
    with control.claim(ledger, live, req.recover) as owner:
        record = public_record(ledger, doc, fleet, req)
        if transaction(record) != expected or item != public.live(ledger, doc, req.key):
            raise Hold("Reviewed public observation changed")
        live.full()
        owner.bind(req.key, "smoke", record)
    return "Verified all public pulls at " + item["index"]


def check_approval(ledger, req):
    fence(ledger, req)
    if (ledger.head or "empty") != os.environ["REVIEWED_HEAD"]:
        raise Hold("Ledger changed while awaiting review")
    expected = os.environ["REVIEWED_PIN"]
    if not re.fullmatch("[0-9a-f]{64}", expected):
        raise Hold("Missing preflight binding")
    return expected


def observe(repo, req):
    guard.check_root()
    guard.check_context(WORKFLOW, os.environ)
    guard.main_rules()
    guard.environment("registry-publish", guard.REGISTRY)
    doc = policy()
    ledger = Ledger(repo)
    print(json.dumps(summary(ledger, doc), sort_keys=True))
    if req.op == "catalog-check":
        print(
            "Observed public listing", json.dumps(listing.current(repo), sort_keys=True)
        )
    if req.op in ("inventory", "rollback-check"):
        if ledger.head:
            raise Hold("Initial inventory applies only before bootstrap")
        history = origin.initial(repo)
        print("Activation inventory", transaction(history))
        print("Floor", history["floor"], "closed through", history["closed"])
        if req.op == "rollback-check":
            print(
                "Verified public rollback graphs",
                json.dumps(rollback.rehearsal(repo, history), sort_keys=True),
            )
    if doc["channels"][req.app]["route"] == "sealed":
        for purpose in ("read", "control"):
            guard.gate(req.app, WORKFLOW, purpose)
        for purpose in ("ingest", "restore"):
            guard.environment(guard.ROLES[purpose], doc["archive"][purpose])
    drained(req.app)


def main(stage):
    req = request(os.environ)
    repo = load_manifest(Path("fleet.yml")).repo(req.app)
    if stage == "preflight" and req.op in OBSERVE:
        observe(repo, req)
        return
    if req.op in OBSERVE or stage not in (
        {"preflight", "access", "restore", "transfer"}
        if req.op == "promote"
        else {"preflight", "rollback"}
        if req.op == "rollback"
        else {"preflight", "control"}
    ):
        raise Hold("Unexpected dispatch stage")
    purpose = "read" if req.op in {"promote", "rollback"} else "control"
    doc, fleet, run = guard.gate(
        req.app, WORKFLOW, purpose, approved=stage != "preflight"
    )
    if stage in ("preflight", "control", "transfer", "rollback"):
        drained(req.app)
    if stage == "preflight":
        ledger = Ledger(repo)
        print(json.dumps(summary(ledger, doc), sort_keys=True))
        pin = preflight(ledger, doc, fleet, req)
        if ledger._remote() != ledger.head:
            raise Hold("Preflight changed before review")
        print("Review pin", pin)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
            print("head=" + (ledger.head or "empty"), file=out)
            print("pin=" + pin, file=out)
        return
    if stage in ("access", "restore"):
        ledger = Ledger(repo)
        expected = check_approval(ledger, req)
        row = publish.receipt(ledger, doc, fleet, req.key, req.archive)
        publish.match_approval(row, expected)
        if guard.single_host(doc):
            if os.environ.get("FLEET_ARCHIVE_CONFIG"):
                raise Hold("Unexpected cloud credentials for local replay")
            if stage == "restore":
                _, source = publish.source_record(ledger, doc, req.key)
                target = store()
                nas_release.replay(
                    target,
                    repo,
                    req.key,
                    source,
                    doc,
                    row,
                    recovering="build" in ledger.data["active"]["records"],
                )
                build = publish.verify_local(target, repo, req.key, source, doc, row)
                print("Verified original NAS-backed candidate", build["index"])
            return
        config = guard.cloud_target(doc, "read", export=stage == "access")
        if stage == "restore":
            _, source = publish.source_record(ledger, doc, req.key)
            vault = Vault(config, doc["archive"]["policy"], "read", f"fleet-{run}-1")
            build = publish.restore(vault, store(), repo, req.key, source, doc, row)
            print("Recovered candidate", build["index"])
        return
    with api.ledger_access(doc):
        ledger = Ledger(repo)
        expected = check_approval(ledger, req)
        if stage == "transfer":
            result = publish.publish(
                ledger,
                doc,
                fleet,
                run,
                req.key,
                req.archive,
                req.recover,
                expected,
                store(),
            )
        elif stage == "rollback":
            result = rollback.execute(
                ledger, doc, fleet, run, req.key, req.previous, req.recover, expected
            )
        elif req.op == "verify-smoke":
            result = bind_public(ledger, doc, fleet, run, req, expected)
        elif req.op in listing.OPERATIONS:
            result = listing.execute(ledger, doc, fleet, run, req, expected)
        else:
            result = control.control(
                ledger,
                doc,
                fleet,
                run,
                req.op,
                req.key,
                req.first,
                req.second,
                req.recover,
                expected,
            )
        print(result)
        print(json.dumps(summary(ledger, doc), sort_keys=True))


def store():
    return EvidenceStore(Path(os.environ["RUNNER_TEMP"]) / "release")


if __name__ == "__main__":
    main(sys.argv[1])
