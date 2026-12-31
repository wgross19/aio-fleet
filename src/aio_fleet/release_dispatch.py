"""Manual protected controller. No action is inferred from untrusted app data."""

import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from aio_fleet import production_publish as publish
from aio_fleet import release_api as api
from aio_fleet import release_controller as control
from aio_fleet import release_gate as guard
from aio_fleet import release_listing as listing
from aio_fleet import release_origin as origin
from aio_fleet import release_readback as public
from aio_fleet import release_retirement as retirement
from aio_fleet import release_rollback as rollback
from aio_fleet import release_smoke as smoke
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.field_evidence import GB_RESERVATION
from aio_fleet.hosted_receipts import positive
from aio_fleet.journal import transaction
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST, SHA
from aio_fleet.publisher_policy import APPS
from aio_fleet.release_build import policy
from aio_fleet.release_ledger import Ledger
from aio_fleet.release_owner import WORKFLOW
from aio_fleet.release_setup import legacy_queue
from aio_fleet.sealed_transfer import _unique
from aio_fleet.upstream import http_json

OBSERVE = {"status", "inventory", "catalog-check", "rollback-check"}
VERSIONED = (
    control.EDIT
    | listing.OPERATIONS
    | {"bind-source", "promote", "verify-smoke", "rollback", "retire"}
)
PR_IDS = {
    "SOURCE_PR": {"merge-source", "release-pr", "merge-release", "bind-source"},
    "RELEASE_PR": {"merge-release", "bind-source"},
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
    report: dict | None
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
        or (
            recover
            and (op in OBSERVE | {"bootstrap", "retire"} or not SHA.fullmatch(recover))
        )
        or (op == "recover" and not recover)
    ):
        raise Hold("Unexpected channel, operation, reservation or recovery commit")
    raw = env.get("QUALIFICATION", "")
    report = None
    if op == "promote":
        if not raw or len(raw.encode()) > 48000:
            raise Hold("Missing or oversized public qualification")
        try:
            report = json.loads(raw, object_pairs_hook=_unique)
        except ValueError:
            raise Hold("Expected compact qualification JSON") from None
        if (
            not isinstance(report, dict)
            or not isinstance(report.get("build_run"), str)
            or not re.fullmatch("[1-9][0-9]{0,18}", report["build_run"])
            or report.get("reservation") != key
        ):
            raise Hold("Expected qualification for this reservation and build")
    elif raw:
        raise Hold("Unexpected qualification")
    ids = {}
    for name, required in PR_IDS.items():
        value = env[name]
        if op in required:
            if not re.fullmatch("[1-9][0-9]{0,18}", value):
                raise Hold("Required positive " + name)
            ids[name] = positive(int(value))
        elif value:
            raise Hold("Unexpected " + name)
        else:
            ids[name] = None
    return Request(
        app,
        op,
        key,
        recover,
        first=ids["SOURCE_PR"],
        second=ids["RELEASE_PR"],
        report=report,
        smoke=ids["SMOKE_RUN"],
        catalog=ids["CATALOG_PR"],
        previous=previous,
    )


def drained(app, read=http_json):
    """Reject old publishers even across workflow revisions and runner restarts."""
    if app not in APPS or legacy_queue(read, os.getenv("GITHUB_SHA"))[app]:
        raise Hold("Competing legacy publisher")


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
        "retired": sorted(data.get("retired", {})),
        "bound": sorted(active.get("records", {})),
        "observations": active.get("verified", []),
    }


def preflight(ledger, doc, fleet, req):
    fence(ledger, req)
    if req.op == "retire":
        review = retirement.prepare(ledger, doc, fleet, req.key)
        print("Retire unpublished source only", json.dumps(review, sort_keys=True))
        return transaction(review)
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
        with TemporaryDirectory() as tmp:
            row = publish.receipt(
                EvidenceStore(Path(tmp) / "review"),
                ledger,
                doc,
                fleet,
                req.key,
                req.report,
            )
        print(
            "Review native artifacts and field evidence",
            json.dumps(row, sort_keys=True),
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


def review_summary(ledger, report, pin):
    """Only validated fields, after the preflight head has been rechecked."""
    host = report["docker_man"]
    source = ledger.data["active"]["records"]["source"]
    measured = datetime.fromisoformat(report["measured_at"]).isoformat()
    lines = [
        "## Publication review",
        "Both registries will receive this candidate, including `latest`. "
        "Automatic updates may start immediately. Catalog delivery is separate.",
        "",
        f"- {ledger.repo.name} `{source['floor']}` → `{report['version']}`",
        f"- App `{report['source']}` • build `{report['build_run']}`",
        f"- Candidate `{report['index']}`",
        f"- Evidence `{host.get('mode', 'native')}` • measured `{measured}`",
    ]
    for cpu, row in report["platforms"].items():
        work = row["workload"]
        lines.append(
            f"- {cpu} `{row['subject']}` • {work['requests']} requests, "
            f"{work['errors']} errors • {len(row['upgrades'])} upgrade cases"
        )
        for tag, case in row["upgrades"].items():
            path = "assisted" if "assisted" in case else "upgrade and rollback"
            lines.append(f"  - `{tag}` • {path}")
        if "recovery" in row:
            lines.append(
                "  - Recovery-only predecessor. Verify separate restore evidence."
            )
        if "stateful" in row:
            lines.append(
                "  - Interrupted migration, restored credentials, provider and data checks passed."
            )
    if host.get("mode") == "dind_verified":
        lines.append(
            f"- {len(host['cases'])} template cases • matrix "
            f"`{host['observed']['matrix']['run']}` • supplemental "
            f"`{host['observed']['supplement']['run']}`"
        )
    lines.extend(
        [
            f"- Reservation `{report['reservation']}` • ledger `{ledger.head}`",
            f"- Report SHA-256 `{transaction(report)}`",
            f"- Preflight pin `{pin}`",
            "",
            "Check original jobs, restore evidence, assisted paths and advisory before approval.",
            "After a partial transfer keep the exact report and ZIPs. Never replace the bound build.",
        ]
    )
    return "\n".join(lines)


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
        drained(req.app)
    else:
        try:
            drained(req.app)
        except Hold:
            print("::warning::Legacy publisher drain unverified. Hold cutover.")


def migration_pin(req, fleet, run, head, pin):
    """Bind the release-control approval to one run and one inventory."""
    return transaction(
        {
            "purpose": "gbrain-migration-review-v1",
            "app": req.app,
            "reservation": req.key,
            "report": transaction(req.report),
            "fleet": fleet,
            "run": run,
            "ledger": head,
            "preflight": pin,
        }
    )


def migration_gate(stage, req, doc, fleet, run):
    # guard.gate checks registry-publish and the first-attempt workflow identity.
    # The additional environment has no credentials exposed in this job.
    guard.environment(
        guard.CONTROL,
        doc["controller"]["environment"],
        None if stage == "preflight" else run,
    )
    if stage in {"stage", "transfer"}:
        expected = migration_pin(
            req, fleet, run, os.environ["REVIEWED_HEAD"], os.environ["REVIEWED_PIN"]
        )
        if os.getenv("GBRAIN_DECISION") != expected:
            raise Hold("Missing or changed protected GBrain migration decision")


def main(stage):
    req = request(os.environ)
    repo = load_manifest(Path("fleet.yml")).repo(req.app)
    if stage == "preflight" and req.op in OBSERVE:
        observe(repo, req)
        return
    migration = (
        req.app == "gbrain-aio" and req.op == "promote" and req.key == GB_RESERVATION
    )
    if req.op in OBSERVE or stage not in (
        {"preflight", "stage", "transfer"} | ({"migration"} if migration else set())
        if req.op == "promote"
        else (
            {"preflight", "rollback"}
            if req.op == "rollback"
            else {"preflight", "control"}
        )
    ):
        raise Hold("Unexpected dispatch stage")
    purpose = "read" if req.op in {"promote", "rollback"} else "control"
    doc, fleet, run = guard.gate(
        req.app, WORKFLOW, purpose, approved=stage not in {"preflight", "migration"}
    )
    if migration:
        migration_gate(stage, req, doc, fleet, run)
    drained(req.app)
    if stage == "migration":
        ledger = Ledger(repo)
        expected = check_approval(ledger, req)
        if (
            preflight(ledger, doc, fleet, req) != expected
            or ledger._remote() != ledger.head
        ):
            raise Hold("GBrain migration inventory or ledger changed")
        decision = migration_pin(req, fleet, run, ledger.head, expected)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
            print("decision=" + decision, file=out)
        print("Protected GBrain migration review", decision)
        return
    if stage == "preflight":
        ledger = Ledger(repo)
        print(json.dumps(summary(ledger, doc), sort_keys=True))
        pin = preflight(ledger, doc, fleet, req)
        if ledger._remote() != ledger.head:
            raise Hold("Preflight changed before review")
        if req.op == "promote" and os.getenv("GITHUB_STEP_SUMMARY"):
            with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as out:
                print(review_summary(ledger, req.report, pin), file=out)
        print("Review pin", pin)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
            print("head=" + (ledger.head or "empty"), file=out)
            print("pin=" + pin, file=out)
        return
    if stage == "stage":
        ledger = Ledger(repo)
        expected = check_approval(ledger, req)
        row = publish.receipt(store(), ledger, doc, fleet, req.key, req.report)
        publish.match_approval(row, expected)
        print("Verified approved candidate", row["index"])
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
                req.report,
                req.recover,
                expected,
                store(),
            )
        elif stage == "rollback":
            result = rollback.execute(
                ledger, doc, fleet, run, req.key, req.previous, req.recover, expected
            )
        elif req.op == "retire":
            result = retirement.execute(ledger, doc, fleet, run, req.key, expected)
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
